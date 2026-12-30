"""Interruptions of every stage, and what a later process reads about them: checkpoints, attempts and identities."""

import json
import os
import smtplib
from unittest import mock

import requests

from daily_news import analyse, batches, group, publish, retrieve, timeline, write
from daily_news.model import prompt_version
from tests import test_records
from tests.collector_fixture import WINDOW_END
from tests.publishing_fixture import SETTINGS, FakeGmail, deploy, release_files
from tests.test_events import PROFILE, GroupingCase
from tests.test_records import CLAIM
from tests.test_retrieval import SITE, page
from tests.test_stories import CANDIDATE, WritingModel, first_words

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
