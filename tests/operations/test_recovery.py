"""Interruptions of every stage and of the morning workflow, and what a later process and a reader see of them."""

import asyncio
import contextlib
import io
import hashlib
import json
import os
import smtplib
import threading
import time
from datetime import date, datetime, timedelta, timezone
from datetime import time as time_of_day
from email.utils import format_datetime
from unittest import mock

import requests
from prefect.client.orchestration import get_client
from prefect.client.schemas.actions import WorkPoolCreate
from prefect.server.schemas.schedules import CronSchedule
from prefect.testing.utilities import prefect_test_harness

from daily_news import analyse, freshness, group, morning, publish, retrieve, timeline, write
from daily_news.storage import batches
from daily_news.curation import selection
from daily_news.curation.model import prompt_version
from tests.curation import test_records
from tests.collector_fixture import WINDOW_END
from tests.publishing_fixture import SETTINGS, FakeGmail, deploy, release_files
from tests.curation.test_events import PROFILE, GroupingCase
from tests.curation.test_records import CLAIM
from tests.collection.test_retrieval import SITE, feed, page
from tests.curation.test_stories import CANDIDATE, WritingModel, first_words

setUpModule, tearDownModule = test_records.setUpModule, test_records.tearDownModule

# What each stage saves of its work. The last step of a run still adds rank, place and featured.
CHECKPOINTS = {
    "collection": ["SELECT to_jsonb(s) AS row FROM source_results s JOIN runs USING (batch_id) WHERE run_id = %s"],
    "retrieval": ["SELECT to_jsonb(p) AS row FROM evidence_pages p WHERE evidence_id = %s"],
    "analysis": ["SELECT to_jsonb(r) AS row FROM records r WHERE analysis_id = %s"],
    "grouping": [
        "SELECT to_jsonb(c) AS row FROM event_comparisons c WHERE grouping_id = %s",
        "SELECT to_jsonb(e) - 'rank' AS row FROM events e WHERE grouping_id = %s AND outcome IS NOT NULL",
    ],
    "writing": ["SELECT to_jsonb(s) - 'place' - 'featured' AS row FROM stories s WHERE writing_id = %s"],
}


class RecoveryCase(GroupingCase):
    model_class = WritingModel

    def setUp(self):
        super().setUp()
        self.gmail = FakeGmail()
        for patch in (self.gmail.patch(), mock.patch.dict(os.environ, SETTINGS)):
            patch.start()
            self.addCleanup(patch.stop)
        (self.operator.folder / "candidate.json").write_text(json.dumps({"write_story": CANDIDATE}))

    def rows(self, query, *values):
        with batches.connect(test_records.DSN, self.operator.schema) as connection:
            return connection.execute(query, values).fetchall()

    def saved(self, stage, run_id):
        return [row["row"] for query in CHECKPOINTS[stage] for row in self.rows(query, run_id)]

    def timeline(self, some_id):
        """The stages by name, and the publication."""
        found = self.command(timeline, some_id)
        return {stage["stage"]: stage for stage in found["stages"]}, found["publication"]

    def started_id(self):
        return self.errors.getvalue().split()[1]

    def group_two_reports(self):
        reports = ("Vote", "The council of Mockhaven approved its budget."), ("Quake", "An earthquake shook Examplia.")
        return self.run_grouping(self.analyse(self.collect_reports(*reports)))["grouping_id"]


class InterruptionTests(RecoveryCase):
    def test_every_interrupted_stage_reuses_what_it_committed_with_the_inputs_it_started_with(self):
        self.script_the_collected_fixture()
        run_ids, before = {}, {}

        def interrupted(stage, run_id):
            run_ids[stage], before[stage] = run_id, self.saved(stage, run_id)
            self.assertIsNone(self.timeline(run_id)[0][stage]["committed_at"])

        self.operator.site.held = "/markets.xml"
        process = self.operator.start("run", "--config", "registry.toml", "--window-end", WINDOW_END)
        self.assertTrue(self.operator.site.waiting.wait(30))
        process.kill()
        interrupted("collection", process.communicate()[1].split()[1])
        self.operator.site.held = None
        (self.operator.folder / "registry.toml").write_text("")  # The run froze its sources.
        batch_id = self.operator.command("resume", run_ids["collection"])["batch_id"]

        self.model.answers["https://stories.example/5"] = [KeyboardInterrupt(), page(CLAIM)]
        with self.assertRaises(KeyboardInterrupt):
            self.retrieve(batch_id)
        interrupted("retrieval", self.started_id())
        evidence_id = self.command(retrieve, "resume", run_ids["retrieval"])["evidence_id"]

        send = self.model.send

        def send_six(adapter, request, **options):
            if len(self.model.asked) == 6:
                raise KeyboardInterrupt
            return send(adapter, request, **options)

        with mock.patch.object(self.model, "send", send_six), self.assertRaises(KeyboardInterrupt):
            self.command(analyse, "run", evidence_id)
        interrupted("analysis", self.started_id())
        self.assertNotEqual(self.retrieve(batch_id), evidence_id)  # A newer version of the evidence.
        analysis_id = self.command(analyse, "resume", run_ids["analysis"])["analysis_id"]

        self.model.interruptions = {"events": [requests.ConnectionError()] * 3}
        self.run_grouping(analysis_id, exit_code=2)
        interrupted("grouping", self.started_id())
        grouping_id = self.command(group, "resume", run_ids["grouping"])["grouping_id"]

        prompts = []

        def write_two(question, prompt):
            prompts.append(prompt)
            return first_words(question) if len(prompts) <= 2 else requests.ConnectionError()

        self.model.write = write_two
        self.command(write, "run", grouping_id, "--prompts", "candidate.json", exit_code=2)
        interrupted("writing", self.started_id())
        (self.operator.folder / "candidate.json").unlink()
        self.model.write = lambda question, prompt: prompts.append(prompt) or first_words(question)
        edition_id = self.command(write, "resume", run_ids["writing"])["writing_id"]

        stages, publication = self.timeline(edition_id)
        self.assertIsNone(publication)
        self.assertEqual({name: stage["run_id"] for name, stage in stages.items()}, run_ids)
        self.assertEqual(
            [stages[name]["input_id"] for name in CHECKPOINTS], [None, batch_id, evidence_id, analysis_id, grouping_id]
        )
        self.assertEqual(set(prompts), {CANDIDATE})
        self.assertEqual(stages["writing"]["prompt_versions"]["write_story"], prompt_version(CANDIDATE))
        self.assertEqual(
            stages["analysis"]["prompt_versions"]["draft_record"], prompt_version(analyse.PROMPTS["draft_record"])
        )
        reasons = {
            **dict.fromkeys(("collection", "retrieval", "analysis"), "interrupted"),
            **dict.fromkeys(("grouping", "writing"), "transport: ConnectionError"),
        }
        for name, stage in stages.items():
            with self.subTest(name):
                after = self.saved(name, run_ids[name])
                self.assertTrue(before[name])
                self.assertLess(len(before[name]), len(after))
                for row in before[name]:
                    self.assertIn(row, after)
                self.assertEqual(stage["checkpoints"], len(after))
                first, second = stage["starts"]
                self.assertEqual((first["reused"], second["reused"]), (0, len(before[name])))
                self.assertEqual((first["rerun"], second["rerun"]), (0, 1))
                self.assertIsNone(first["elapsed_seconds"])
                self.assertGreater(second["elapsed_seconds"], 0)
                self.assertGreaterEqual(first["attempts"].get(reasons[name], 0), 1)
                self.assertIsNotNone(stage["committed_at"])

        # A finished edition is only reported on.
        self.command(write, "resume", edition_id)
        self.assertEqual(self.timeline(edition_id), (stages, None))

    def test_a_reference_that_was_retrieved_before_the_interruption_is_not_fetched_again(self):
        analysis_id = self.analyse(self.collect_reports(("Bridge", f"The bridge opened. See {SITE}/earlier.")))
        grouping_id = self.run_grouping(analysis_id)["grouping_id"]
        self.model.answers[f"{SITE}/earlier"] = [page("The bridge of Synthville was planned in 1990. " * 6)]
        self.model.write = lambda question, prompt: (
            {"references": ["r1"]} if question.get("references") else requests.ConnectionError()
        )
        self.command(write, "run", grouping_id, exit_code=2)
        writing_id = self.started_id()

        def cite_the_reference(question, prompt):
            if question.get("references"):
                return {"references": ["r1"]}
            answer = first_words(question)
            answer["sections"]["lead"]["passages"] = ["r1p1"]
            return answer

        self.model.write = cite_the_reference
        self.command(write, "resume", writing_id)
        self.assertEqual(self.model.requested.count(f"{SITE}/earlier"), 1)
        (reference,) = self.rows("SELECT evidence_id::text FROM evidence_runs WHERE config ? 'references_for'")
        (story,) = self.command(write, "show", writing_id)["stories"]
        self.assertEqual(story["reference_evidence_id"], reference["evidence_id"])
        self.assertEqual(story["sections"][0]["citations"][0]["evidence_id"], reference["evidence_id"])

    def test_a_reference_that_failed_before_the_interruption_is_fetched_again(self):
        analysis_id = self.analyse(
            self.collect_reports(("Bridge", f"The bridge opened. See {SITE}/down and {SITE}/earlier."))
        )
        grouping_id = self.run_grouping(analysis_id)["grouping_id"]
        busy, text = (503, b"", {"Retry-After": "0"}), page("The bridge of Synthville was planned in 1990. " * 6)
        # The site is back when the writing is resumed, or still down. Then the other reference is used as it was saved.
        for name, answers, cited, version in (("back", [*[busy] * 3, text], "r1p1", 1), ("down", [busy], "r2p1", 0)):
            with self.subTest(name):
                self.model.requested.clear()
                self.model.answers.update({f"{SITE}/down": answers, f"{SITE}/earlier": [text]})

                both = {"references": ["r1", "r2"]}
                self.model.write = lambda question, prompt: (
                    both if question.get("references") else requests.ConnectionError()
                )
                self.command(write, "run", grouping_id, exit_code=2)
                writing_id = self.started_id()
                self.assertEqual(self.model.requested.count(f"{SITE}/down"), 3)

                def cite_a_reference(question, prompt):
                    if question.get("references"):
                        return both
                    answer = first_words(question)
                    answer["sections"]["lead"]["passages"] = [cited]
                    return answer

                self.model.write = cite_a_reference
                self.command(write, "resume", writing_id)
                self.assertEqual(self.model.requested.count(f"{SITE}/down"), 4 if name == "back" else 6)
                self.assertEqual(self.model.requested.count(f"{SITE}/earlier"), 1)
                versions = self.rows(
                    "SELECT evidence_id::text FROM evidence_runs WHERE config->>'references_for' = %s ORDER BY version",
                    writing_id,
                )
                (story,) = self.command(write, "show", writing_id)["stories"]
                (citation,) = story["sections"][0]["citations"]
                self.assertEqual(citation["evidence_id"], versions[version]["evidence_id"])
                self.assertEqual(story["reference_evidence_id"], citation["evidence_id"])


class PublicationTests(RecoveryCase):
    def export_and_deploy(self):
        edition_id = self.command(write, "run", self.group_two_reports())["writing_id"]
        self.command(publish, "export", edition_id)
        deploy(self, release_files(self, edition_id))
        return edition_id

    def test_recovery_records_what_pages_serves_once_and_never_repeats_an_uncertain_email(self):
        edition_id = self.export_and_deploy()
        self.gmail.failures = {"send": SystemExit()}
        with self.assertRaises(SystemExit):
            self.command(publish, "resume", edition_id)
        self.gmail.failures = {}
        self.rows("UPDATE releases SET public_url = NULL, verified_at = NULL RETURNING edition_id")
        downloads = self.model.requested.count(f"{SITE}/index.html")

        receipts = []
        for _ in range(2):
            self.command(publish, "resume", edition_id, exit_code=2)
            self.assertIn("may have been sent", self.errors.getvalue())
            receipts += self.rows("SELECT edition_id::text, public_url, verified_at FROM releases")
        self.assertEqual((receipts[0]["edition_id"], receipts[0]["public_url"]), (edition_id, f"{SITE}/"))
        self.assertIsNotNone(receipts[0]["verified_at"])
        self.assertEqual(receipts, receipts[:1] * 2)
        self.assertEqual(self.model.requested.count(f"{SITE}/index.html"), downloads + 1)
        self.assertEqual(len(self.gmail.tried), 1)
        _, publication = self.timeline(edition_id)
        self.assertEqual(publication["public_edition_id"], edition_id)
        self.assertEqual([attempt["outcome"] for attempt in publication["email_attempts"]], ["uncertain"])

    def test_recovery_writes_no_receipt_for_a_release_that_pages_does_not_serve(self):
        edition_id = self.export_and_deploy()
        self.model.answers[f"{SITE}/index.html"] = [(200, b"another page", {})]
        self.command(publish, "resume", edition_id, exit_code=2)
        self.assertEqual(self.gmail.tried, [])
        self.assertIsNone(self.command(publish, "show", edition_id)["verified_at"])

    def test_a_competing_recovery_sends_no_second_email(self):
        edition_id, refused = self.export_and_deploy(), []

        class CompetingGmail(FakeGmail):
            def send_message(gmail, message):
                self.command(publish, "resume", edition_id.upper(), exit_code=2)
                refused.append(self.errors.getvalue())
                super().send_message(message)

        self.gmail = CompetingGmail()
        with self.gmail.patch():
            self.command(publish, "resume", edition_id)
            self.command(publish, "resume", edition_id)
        self.assertEqual(len(self.gmail.taken), 1)
        self.assertIn("Another process", refused[0])

    def test_recovery_sends_a_rejected_email_again(self):
        edition_id = self.export_and_deploy()
        self.gmail.failures = {"login": smtplib.SMTPAuthenticationError(535, b"no")}
        self.command(publish, "resume", edition_id, exit_code=2)
        self.gmail.failures = {}
        attempts = self.command(publish, "resume", edition_id)["email_attempts"]
        self.assertEqual([attempt["outcome"] for attempt in attempts], ["rejected", "accepted"])


class ReplayTests(RecoveryCase):
    def test_competing_resumes_keep_one_result_and_a_changed_input_is_a_distinct_replay(self):
        grouping_id = self.group_two_reports()
        self.model.write = lambda question, prompt: requests.ConnectionError()
        self.command(write, "run", grouping_id, exit_code=2)
        edition_id, refused = self.started_id(), []

        def compete(question, prompt):
            # Another process starts while this one waits for the model, whichever way the ID is written.
            for spelling in (edition_id, edition_id.upper(), edition_id.replace("-", "")):
                self.command(write, "resume", spelling, exit_code=2)
                refused.append(self.errors.getvalue())
            return first_words(question)

        self.model.write = compete
        with mock.patch.dict(os.environ, {"NEWS_LLM_QUEUE_TIMEOUT_SECONDS": "0.1"}):
            self.command(write, "resume", edition_id)
        self.assertEqual(len(refused), 6)
        for message in refused:
            self.assertIn("Another process is working on this run", message)
        stages, _ = self.timeline(edition_id)
        self.assertEqual([start["number"] for start in stages["writing"]["starts"]], [1, 2])
        self.assertEqual(stages["writing"]["starts"][1]["attempts"], {"ok": 4})
        self.assertEqual(stages["writing"]["checkpoints"], 2)
        edition = self.command(write, "show", edition_id)

        # An experiment cannot take over the finished edition or one that was interrupted, and gets its own.
        self.model.write = lambda question, prompt: first_words(question)
        replays = {
            "the same inputs": self.command(write, "run", grouping_id)["writing_id"],
            "another prompt": self.command(write, "run", grouping_id, "--prompts", "candidate.json")["writing_id"],
        }
        with mock.patch.dict(os.environ, {"NEWS_LLM_MODEL": "another"}):
            self.assertEqual(self.command(write, "resume", edition_id)["writing_id"], edition_id)
            replays["another model"] = self.command(write, "run", grouping_id)["writing_id"]
        found = {name: self.timeline(replay_id)[0] for name, replay_id in replays.items()}
        self.assertEqual(len({edition_id, *replays.values()}), 4)
        for name, replay in found.items():
            with self.subTest(name):
                self.assertEqual(replay["grouping"], stages["grouping"])
                self.assertEqual(replay["writing"]["checkpoints"], 2)
                self.assertEqual(
                    replay["writing"]["inputs_sha256"] == stages["writing"]["inputs_sha256"], name == "the same inputs"
                )
        self.assertNotEqual(*(found[name]["writing"]["inputs_sha256"] for name in ("another prompt", "another model")))

        # A change further back shows in the stage where it was made, and in all that follow from it.
        analysis_id = stages["analysis"]["run_id"]
        self.write_history()
        profile = {**json.loads(PROFILE.read_text()), "version": "experiment"}
        (self.operator.folder / "profile.json").write_text(json.dumps(profile))
        arguments = ("--profile", "profile.json", "--history", "history.json")
        experiment = self.command(group, "run", analysis_id, *arguments)["grouping_id"]
        changed, _ = self.timeline(self.command(write, "run", experiment)["writing_id"])
        same = [name for name in stages if changed[name]["inputs_sha256"] == stages[name]["inputs_sha256"]]
        self.assertEqual(same, ["collection", "retrieval", "analysis"])

        self.assertEqual(self.command(write, "show", edition_id), edition)
        self.assertEqual(self.timeline(edition_id)[0], stages)


class FreshnessTests(RecoveryCase):
    """The check from outside, of releases that were exported, deployed and read back. All times are in UTC."""

    def publish_edition(self, cutoff, finished):
        report = "Vote", "The council of Mockhaven approved its budget."
        grouping_id = self.run_grouping(self.analyse(self.collect_reports(report, window_end=cutoff)))["grouping_id"]
        edition_id = self.command(write, "run", grouping_id)["writing_id"]
        self.rows(
            "UPDATE writing_runs SET committed_at = %s WHERE writing_id = %s RETURNING writing_id", finished, edition_id
        )
        self.command(publish, "export", edition_id)
        files = release_files(self, edition_id)
        deploy(self, files)
        self.command(publish, "verify", edition_id)
        return files

    def check(self, now):
        return freshness.check_edition(SITE, datetime.fromisoformat(now))

    def test_yesterdays_edition_that_was_finished_this_morning_is_not_this_mornings(self):
        # The edition of 30 December, finished on 31 December at 06:30 in Auckland.
        self.publish_edition(cutoff="2026-12-29T14:00:00+00:00", finished="2026-12-30T17:30:00+00:00")
        self.assertTrue(self.check("2026-12-30T17:59:00+00:00")["healthy"])
        for now in ("2026-12-30T18:00:00+00:00", "2026-12-30T18:30:00+00:00"):
            missed = self.check(now)
            self.assertFalse(missed["healthy"])
            self.assertIn("does not serve the edition of 2026-12-31", missed["problem"])

    def test_each_edition_is_accepted_until_the_next_is_due_across_daylight_saving_changes(self):
        # In Auckland clocks go back on 5 April 2026, and forward on 27 September.
        editions = (
            # The cutoff at 03:00, the deadline at 07:00, and the next deadline.
            ("2026-04-03T14:00:00+00:00", "2026-04-03T18:00:00+00:00", "2026-04-04T19:00:00+00:00"),
            ("2026-04-04T15:00:00+00:00", "2026-04-04T19:00:00+00:00", "2026-04-05T19:00:00+00:00"),
            ("2026-09-25T15:00:00+00:00", "2026-09-25T19:00:00+00:00", "2026-09-26T18:00:00+00:00"),
            ("2026-09-26T14:00:00+00:00", "2026-09-26T18:00:00+00:00", "2026-09-27T18:00:00+00:00"),
        )
        minute = timedelta(minutes=1)
        for cutoff, deadline, next_deadline in editions:
            with self.subTest(cutoff):
                due, next_due = datetime.fromisoformat(deadline), datetime.fromisoformat(next_deadline)
                files = self.publish_edition(cutoff, finished=(due - timedelta(hours=1)).isoformat())
                # Before its own deadline it is early, which is no reason for an alert.
                for now in (due - minute, due, next_due - minute):
                    self.assertTrue(freshness.check_edition(SITE, now)["healthy"], now)
                self.assertFalse(freshness.check_edition(SITE, next_due)["healthy"])
                # The same holds when the writing finished an hour before the next deadline.
                delayed = {"generated_at": (next_due - timedelta(hours=1)).isoformat()}
                deploy(self, {"release.json": json.dumps({**json.loads(files["release.json"]), **delayed})})
                self.assertTrue(freshness.check_edition(SITE, next_due - minute)["healthy"])
                self.assertFalse(freshness.check_edition(SITE, next_due)["healthy"])

    def test_manual_refresh_expires_at_next_deadline(self):
        files = self.publish_edition("2026-12-30T14:00:00+00:00", finished="2026-12-30T16:00:00+00:00")
        manifest = json.loads(files["release.json"])
        manifest.update(manual_refresh=True, cutoff_at="2026-12-30T15:00:00+00:00")
        deploy(self, {"release.json": json.dumps(manifest)})
        self.assertTrue(self.check("2026-12-30T18:00:00+00:00")["healthy"])
        self.assertFalse(self.check("2026-12-31T18:00:00+00:00")["healthy"])

    def test_a_release_without_a_valid_cutoff_is_unhealthy(self):
        cutoff, now = "2026-12-30T14:00:00+00:00", "2026-12-30T18:30:00+00:00"
        files = self.publish_edition(cutoff, finished="2026-12-30T16:00:00+00:00")
        self.assertTrue(self.check(now)["healthy"])
        manifest = json.loads(files["release.json"])
        del manifest["cutoff_at"]
        faults = {
            "missing": {},
            "empty": {"cutoff_at": None},
            "no date": {"cutoff_at": "soon"},
            "no time zone": {"cutoff_at": "2026-12-31T03:00:00"},
            "a second late": {"cutoff_at": "2026-12-30T14:00:01+00:00"},
        }
        for name, fault in faults.items():
            with self.subTest(name):
                deploy(self, {"release.json": json.dumps({**manifest, **fault})})
                self.assertFalse(self.check(now)["healthy"])


class FakeGitHub:
    """The issues of the repository, in place of requests.Session."""

    def __init__(self):
        self.issues, self.headers = [], {}

    def respond(self, content=None):
        return mock.Mock(json=lambda: content)

    def get(self, url, params, timeout):
        return self.respond([issue for issue in self.issues if issue["state"] == params["state"]])

    def post(self, url, json, timeout):
        self.issues.append({**json, "number": len(self.issues) + 1, "state": "open"})
        return self.respond()

    def patch(self, url, json, timeout):
        self.issues[int(url.rsplit("/", 1)[1]) - 1].update(json)
        return self.respond()


class MorningCase(RecoveryCase):
    """The workflow as Prefect runs it, against a Prefect server of its own."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        private = {"DO_NOT_TRACK": "1", "PREFECT_SERVER_ANALYTICS_ENABLED": "false"}
        cls.enterClassContext(mock.patch.dict(os.environ, private))
        cls.enterClassContext(prefect_test_harness(server_startup_timeout=120))

    def setUp(self):
        super().setUp()
        # Prefect's client needs some rest between its tries when its server is busy.
        time.sleep.side_effect = lambda seconds: threading.Event().wait(min(seconds, 0.2))
        self.due = freshness.latest(3, datetime.now(timezone.utc))
        folder = self.operator.folder / ".local"
        folder.mkdir()
        (folder / "collector.toml").write_text(
            f'[[sources]]\nid = "items"\nroute = "rss"\nurl = "{SITE}/items.xml"\n'
        )
        (self.operator.folder / "evidence.toml").rename(folder / "evidence.toml")
        (folder / "history.json").write_text('{"stories": []}')
        published = format_datetime(self.due.astimezone(timezone.utc) - timedelta(hours=1), usegmt=True)
        items = feed([(f"{SITE}/0", "The council of Mockhaven approved its budget.")])
        self.items = [(200, items.replace(b"Mon, 09 Mar 2026 10:00:00 GMT", published.encode()), {})]
        self.model.answers.update({f"{SITE}/items.xml": self.items, f"{SITE}/0": [(404, b"", {})]})

    def run_morning(self, stopped_by=None):
        with contextlib.chdir(self.operator.folder), contextlib.redirect_stdout(io.StringIO()):
            if stopped_by:
                with self.assertRaises(stopped_by):
                    morning.publish_morning(self.operator.schema)
            else:
                morning.publish_morning(self.operator.schema)
        return self.command(timeline, str(self.due.date()))

    def deploy_the_export(self):
        (folder,) = (self.operator.folder / publish.RELEASE_FOLDER).iterdir()
        deploy(self, release_files(self, folder.name))

    def alerts(self):
        return [message["Subject"] for message in self.gmail.taken if "stopped" in message["Subject"]]


class ScheduleTests(MorningCase):
    def test_one_inactive_run_is_due_at_three_on_each_date_across_daylight_saving_changes(self):
        async def read_deployment():
            async with get_client() as client:
                (deployment,) = await client.read_deployments()
                return deployment

        async def create_pool():
            async with get_client() as client:
                await client.create_work_pool(WorkPoolCreate(name="private", type="process"))

        asyncio.run(create_pool())
        with contextlib.chdir(self.operator.folder), mock.patch.dict(os.environ, {"NEWS_WORK_POOL": "private"}):
            morning.main([])
            here = os.getcwd()
        deployment = asyncio.run(read_deployment())
        self.assertEqual(deployment.entrypoint, "daily_news.morning.publish_morning")
        self.assertEqual(deployment.job_variables, {"working_dir": here})
        self.assertEqual(deployment.global_concurrency_limit.limit, 1)
        (schedule,) = deployment.schedules
        self.assertFalse(schedule.active)

        # In Auckland clocks go back on 5 April 2026, and forward on 27 September.
        for first, hours in ((date(2026, 4, 3), [24, 25, 24]), (date(2026, 9, 25), [24, 23, 24])):
            with self.subTest(first):
                start = datetime.combine(first, time_of_day(0), freshness.HOME_ZONE)
                dates = asyncio.run(CronSchedule(**schedule.schedule.model_dump()).get_dates(n=4, start=start))
                moments = [datetime.fromtimestamp(moment.timestamp(), timezone.utc) for moment in dates]
                gaps = [(later - moment).total_seconds() / 3600 for moment, later in zip(moments, moments[1:])]
                self.assertEqual(gaps, hours)
                for days, moment in enumerate(moments):
                    # However late it starts, it is the edition of the same date and time.
                    for late in (timedelta(), timedelta(minutes=50), timedelta(hours=22, minutes=59)):
                        due = freshness.latest(3, moment + late)
                        self.assertEqual((due, due.date(), due.hour), (moment, first + timedelta(days=days), 3))
                    self.assertEqual(
                        freshness.latest(3, moment - timedelta(seconds=1)).date(), first + timedelta(days=days - 1)
                    )

    def test_a_late_start_is_told_apart_from_slow_processing(self):
        self.command(timeline, "2026-04-05", exit_code=2)  # Creates the tables.
        pinned = (
            # The mornings after the clocks changed were due at 15:00 and at 14:00 UTC.
            ("2026-04-05", "2026-04-04 17:30+00", "2026-04-04 17:40+00", 9000, 600),
            ("2026-09-27", "2026-09-26 14:00+00", "2026-09-26 16:40+00", 0, 9600),
        )
        for name, started, finished, delay, processing in pinned:
            with self.subTest(name):
                scheduled = freshness.latest(3, datetime.fromisoformat(started))
                self.rows(
                    "INSERT INTO morning_attempts (morning, scheduled_at, flow_run_id, stage, started_at, finished_at,"
                    " error) VALUES (%s, %s, gen_random_uuid(), 'collection', %s, %s, 'x') RETURNING attempt_id",
                    scheduled.date(), scheduled, started, finished,
                )
                found = self.command(timeline, name)["morning"]
                self.assertEqual((found["start_delay_seconds"], found["processing_seconds"]), (delay, processing))

    def test_a_late_run_of_an_earlier_morning_does_not_replace_the_current_one(self):
        yesterday = mock.Mock(scheduled_start_time=self.due - timedelta(days=1))
        with mock.patch.object(morning, "flow_run", yesterday):
            with self.assertRaisesRegex(ValueError, "is over"):
                morning.publish_morning(self.operator.schema)
        self.assertEqual(self.model.requested, [])


class DeliveryDrills(MorningCase):
    def setUp(self):
        super().setUp()
        self.github = FakeGitHub()
        settings = {"GITHUB_TOKEN": "synthetic", "GITHUB_REPOSITORY": "owner/news"}
        for patch in (mock.patch.object(requests, "Session", lambda: self.github), mock.patch.dict(os.environ, settings)):
            patch.start()
            self.addCleanup(patch.stop)

    def check_freshness(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return freshness.main(["--site-url", SITE])

    def test_the_production_flow_records_deployment_before_readback_and_owner_delivery(self):
        commit = "a" * 40
        policy = self.operator.folder / ".local/selection.json"
        policy.write_text(json.dumps(selection.DEFAULT_POLICY))

        def push_release(_checkout, directory, edition_id, _diagnostics):
            self.assertEqual(directory.name, edition_id)
            files = release_files(self, edition_id)
            deploy(self, files)
            return commit, {name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}

        with (
            mock.patch.dict(os.environ, {"NEWS_DEPLOY_PAGES": "1", "NEWS_PUBLISH_CHECKOUT": "publisher"}),
            mock.patch.object(publish, "deploy_release", side_effect=push_release) as pushed,
        ):
            found = self.run_morning()
            self.assertEqual(
                [row["stage"] for row in found["morning"]["attempts"]],
                [*CHECKPOINTS, "export", "deployment", "publication"],
            )
            self.assertEqual(found["publication"]["deployment"]["commit"], commit)
            self.assertIsNotNone(found["publication"]["verified_at"])
            self.assertEqual(len(self.gmail.taken), 1)
            frozen, = self.rows("SELECT config FROM writing_runs")
            self.assertEqual(frozen["config"]["selection"]["policy"], selection.DEFAULT_POLICY)
            policy.rename(policy.with_suffix(".disabled"))
            self.assertEqual(self.run_morning(), found)
            self.assertEqual(len(self.gmail.taken), 1)
            pushed.assert_called_once()

    def test_each_failure_shows_its_stage_and_checkpoint_until_a_verified_delivery_clears_the_alert(self):
        # The source is down, twice.
        self.model.answers[f"{SITE}/items.xml"] = [(503, b"", {})]
        for _ in range(2):
            found = self.run_morning(ValueError)["morning"]
            self.assertEqual((found["failed_stage"], found["last_checkpoint"]["stage"]), ("collection",) * 2)
            self.assertEqual(self.check_freshness(), 1)
        self.assertEqual(len(found["attempts"]), 6)
        self.assertEqual(self.alerts(), [f"Daily News stopped at collection, {self.due.date()}"])
        self.assertEqual([issue["state"] for issue in self.github.issues], ["open"])

        # The worker dies during the analysis.
        self.model.answers[f"{SITE}/items.xml"] = self.items
        self.model.drafts = {"Mockhaven": [SystemExit()]}
        found = self.run_morning(SystemExit)
        self.assertEqual(found["morning"]["failed_stage"], "analysis")
        self.assertIsNone(found["morning"]["attempts"][-1]["error"])
        self.assertEqual(found["morning"]["last_checkpoint"]["stage"], "retrieval")
        self.assertIsNotNone(found["morning"]["last_checkpoint"]["committed_at"])
        interrupted_id = found["morning"]["attempts"][-1]["run_id"]

        # Pages serves something else than what was exported.
        for _ in range(2):
            found = self.run_morning(ValueError)["morning"]
            self.assertEqual((found["failed_stage"], found["last_checkpoint"]["stage"]), ("publication", "writing"))
            self.assertIn("Pages does not serve", found["attempts"][-1]["error"])
        self.deploy_the_export()
        self.model.answers[f"{SITE}/index.html"] = [(200, b"another page", {})]
        self.assertEqual(self.check_freshness(), 1)
        self.assertEqual(len(self.alerts()), 2)
        self.assertEqual([issue["state"] for issue in self.github.issues], ["open"])

        self.deploy_the_export()
        found = self.run_morning()
        self.assertIsNone(found["morning"]["failed_stage"])
        self.assertIsNotNone(found["morning"]["delivered_at"])
        self.assertEqual(found["stages"][2]["run_id"], interrupted_id)
        self.assertEqual(self.check_freshness(), 0)
        self.assertEqual([issue["state"] for issue in self.github.issues], ["closed"])

        # Another run of the same morning has nothing left to do.
        self.assertEqual(self.run_morning()["morning"], found["morning"])
        self.assertEqual(len(self.gmail.taken), 3)

    def test_a_model_that_is_down_during_the_analysis_stops_the_edition_there_until_it_is_back(self):
        self.model.drafts = {"Mockhaven": [requests.ConnectionError()] * 9}  # Three requests for each of three attempts.
        found = self.run_morning(ValueError)["morning"]
        failed = [attempt for attempt in found["attempts"] if attempt["stage"] == "analysis"]
        self.assertEqual((found["failed_stage"], len(failed)), ("analysis", 3))
        self.assertEqual(len({attempt["run_id"] for attempt in failed}), 3)
        for attempt in failed:
            self.assertIn("draft_record: transport", attempt["error"])
        self.assertEqual(self.alerts(), [f"Daily News stopped at analysis, {self.due.date()}"])

        # The model is back, and only the deployment is missing.
        found = self.run_morning(ValueError)["morning"]
        self.assertEqual((found["failed_stage"], found["last_checkpoint"]["stage"]), ("publication", "writing"))
        self.deploy_the_export()
        self.assertIsNotNone(self.run_morning()["morning"]["delivered_at"])

    def test_a_connection_that_is_cut_during_a_stage_is_replaced_and_locked_again(self):
        refused = []

        def cut_after(main):
            def work(arguments):
                try:
                    return main(arguments)
                finally:
                    # The stage has closed its own connections, so the workflow is the one that still holds a lock.
                    cut = self.rows(
                        "SELECT pg_terminate_backend(pid, 5000) AS ended FROM pg_locks JOIN pg_database"
                        " ON oid = database WHERE locktype = 'advisory' AND datname = current_database()"
                    )
                    self.assertTrue(any(row["ended"] for row in cut))

            return work

        def compete(question, prompt):
            with self.assertRaisesRegex(ValueError, "Another process"):
                morning.publish_morning(self.operator.schema)
            refused.append(1)
            return first_words(question)

        self.model.write = compete
        with (
            mock.patch.object(analyse, "main", cut_after(analyse.main)),
            mock.patch.object(publish, "main", cut_after(publish.main)),
        ):
            attempts = self.run_morning(ValueError)["morning"]["attempts"]
        self.assertEqual(refused, [1])
        self.assertEqual(
            [attempt["stage"] for attempt in attempts], [*CHECKPOINTS, "export", *["publication"] * 3]
        )
        self.assertEqual([attempt["error"] for attempt in attempts[:-3]], [None] * 6)
        for attempt in attempts[-3:]:
            self.assertIn("Pages does not serve", attempt["error"])
        self.assertEqual(self.alerts(), [f"Daily News stopped at publication, {self.due.date()}"])

    def test_a_missed_morning_is_found_without_the_worker_or_its_database(self):
        self.run_morning(ValueError)
        self.deploy_the_export()
        with mock.patch.dict(os.environ, {"NEWS_DATABASE_URL": ""}):
            today = datetime.combine(self.due.date(), time_of_day(7), freshness.HOME_ZONE)
            tomorrow = datetime.combine(self.due.date() + timedelta(days=1), time_of_day(6, 59), freshness.HOME_ZONE)
            now = max(today, datetime.now(timezone.utc))
            self.assertTrue(freshness.check_edition(SITE, now)["healthy"])
            self.assertTrue(freshness.check_edition(SITE, tomorrow)["healthy"])
            missed = freshness.check_edition(SITE, tomorrow + timedelta(minutes=1))
        self.assertFalse(missed["healthy"])
        self.assertIn("does not serve the edition of", missed["problem"])

    def test_a_second_run_is_refused_while_one_is_working(self):
        refused = []

        def compete(question, prompt):
            with self.assertRaisesRegex(ValueError, "Another process"):
                morning.publish_morning(self.operator.schema)
            refused.append(1)
            return first_words(question)

        self.model.write = compete
        self.run_morning(ValueError)
        self.assertEqual(refused, [1])


class TimelineTests(MorningCase):
    def test_the_morning_reconciles_with_the_retained_stage_and_publication_records(self):
        answers = [requests.ConnectionError()] * 3  # As often as one request is tried.
        self.model.write = lambda question, prompt: answers.pop() if answers else first_words(question)
        verify = publish.verify

        def deployed(connection, edition_id):
            self.deploy_the_export()
            verify(connection, edition_id)

        with mock.patch.object(publish, "verify", deployed):
            found = self.run_morning()
        report, stages = found["morning"], found["stages"]
        (run,) = {attempt["flow_run_id"] for attempt in report["attempts"]}
        self.assertTrue(run)
        self.assertEqual(
            [attempt["stage"] for attempt in report["attempts"]],
            [*CHECKPOINTS, "writing", "export", "publication"],
        )
        self.assertEqual(report["retries"], 1)
        self.assertIn("transport: ConnectionError", stages[-1]["starts"][0]["attempts"])
        self.assertEqual([start["reused"] for start in stages[-1]["starts"]], [0, 0])
        for stage in stages:
            own = [attempt for attempt in report["attempts"] if attempt["stage"] == stage["stage"]]
            self.assertEqual({attempt["run_id"] for attempt in own}, {stage["run_id"]})
            self.assertEqual(len(own), len(stage["starts"]))
            for attempt, start in zip(own, stage["starts"]):
                self.assertLessEqual(attempt["started_at"], start["started_at"])
                self.assertGreaterEqual(attempt["elapsed_seconds"], start["elapsed_seconds"] or 0)

        (release,) = self.rows("SELECT edition_id::text, verified_at FROM releases")
        self.assertEqual(release["edition_id"], stages[-1]["run_id"])
        self.assertEqual(datetime.fromisoformat(report["delivered_at"]), release["verified_at"])
        self.assertAlmostEqual(report["elapsed_seconds"], (release["verified_at"] - self.due).total_seconds())
        self.assertAlmostEqual(
            report["elapsed_seconds"],
            report["start_delay_seconds"] + report["processing_seconds"] + report["waiting_seconds"],
        )
        worked = sum(attempt["elapsed_seconds"] for attempt in report["attempts"][:-1])
        self.assertGreater(report["processing_seconds"], worked)
        self.assertLess(report["processing_seconds"], worked + report["attempts"][-1]["elapsed_seconds"])
        self.assertGreater(report["waiting_seconds"], 0)
