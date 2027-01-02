"""Events and their selection, from the collected batch to what a later process reads, with a scripted model."""

import json
import os
import unittest
from collections import Counter
from datetime import datetime, timedelta
from email.utils import format_datetime
from itertools import combinations
from pathlib import Path
from unittest import mock
from xml.sax.saxutils import escape

import requests

from daily_news import group
from daily_news.storage.batches import open_batch
from daily_news.storage.events import open_events
from daily_news.storage.evidence import open_evidence
from daily_news.storage.records import open_records
from daily_news.collection.routes import CPI_RELEASE_URL
from tests.curation import test_records
from tests.collector_fixture import WINDOW_END
from tests.curation.test_model import URL, completion
from tests.curation.test_records import PipelineCase, ScriptedModel
from tests.collection.test_retrieval import SITE, FakeTransport

setUpModule, tearDownModule = test_records.setUpModule, test_records.tearDownModule

LABELLED = json.loads((Path(__file__).parents[1] / "fixtures/events/labelled.json").read_text())
PROFILE = Path(group.__file__).parent / "legacy/profile.json"
JANUARY = {
    "event_id": "cpi-january",
    "title": "Synthetic consumer prices in January",
    "summary": "The synthetic index SYNTHETIC0 for January 2026 was 100.900.",
    "sources": [{"url": CPI_RELEASE_URL, "published": "2026-02-12T13:30:00+00:00"}],
}
REVISION = "The index for January 2026 was revised from 100.900 to 101.000."


def same(reason="They describe the same act.", **fields):
    return {"same_event": True, "reason": reason, **fields}


def different(reason="They describe different acts."):
    return {"same_event": False, "reason": reason}


def scored(importance=5, relevant=True, reason="It fits the profile."):
    return {"watch": None, "relevant": relevant, "importance": importance, "reason": reason}


class GroupingModel(ScriptedModel):
    """Also compares and scores. `compare` and `score` answer one question. `interruptions` replace whole responses.

    `refuse` gets the name and the questions of each request, and can give a whole response to refuse it.
    """

    def __init__(self):
        super().__init__()
        self.compare, self.score = lambda pair: different(), lambda event: scored()
        self.refuse = lambda name, questions: None
        self.interruptions, self.pairs, self.events, self.grouping_calls = {}, [], [], Counter()

    def send(self, adapter, request, **options):
        messages = json.loads(request.body)["messages"] if request.url == URL else None
        question = json.loads(messages[1]["content"]) if messages else {}
        if messages and messages[0]["content"] == group.CONTROL_PROMPT:
            self.grouping_calls["control"] += 1
            self.answers[URL] = [self.refuse("control", []) or completion('{"ok": true}')]
            return FakeTransport.send(self, adapter, request, **options)
        name = next((name for name in ("pairs", "events") if name in question), None)
        if not name:
            return super().send(adapter, request, **options)
        self.grouping_calls[name] += 1
        getattr(self, name).extend(question[name])
        judge = self.compare if name == "pairs" else self.score
        if refusal := self.refuse(name, question[name]):
            answer = refusal
        elif self.interruptions.get(name):
            answer = self.interruptions[name].pop(0)
        else:
            answer = completion(json.dumps({name: [{"id": row["id"], **judge(row)} for row in question[name]]}))
        self.answers[URL] = [answer]
        return FakeTransport.send(self, adapter, request, **options)


def judge_consumer_prices(pair):
    """As a careful model would answer about the figures of the recorded batch."""
    report = pair["report"]
    if "SYNTHETIC0" not in report["title"]:
        return different()
    if "published_event" in pair:
        if "January" not in report["title"]:
            return different("February is another reporting period.")
        if "101.000" in report["summary"] and "101.000" not in pair["published_event"]["summary"]:
            return same("Both are the January index.", novelty="update", change=REVISION)
        return same("Both give the same January figure.", novelty="repeat")
    if report["title"] == pair["other_report"]["title"]:
        return same("Both are the January index.")
    return different("They are for different reporting periods.")


class GroupingCase(PipelineCase):
    """The components up to the events. tests/test_stories.py uses it too."""

    model_class = GroupingModel

    def analyse(self, batch_id):
        return self.run_analysis(self.retrieve(batch_id))[0]["analysis_id"]

    def write_history(self, *stories):
        (self.operator.folder / "history.json").write_text(json.dumps({"stories": stories}))

    def run_grouping(self, analysis_id, *history, exit_code=0):
        self.write_history(*history)
        arguments = ("--profile", str(PROFILE), "--history", "history.json")
        return self.command(group, "run", analysis_id, *arguments, exit_code=exit_code)

    def open(self, summary):
        return open_events(test_records.DSN, summary["grouping_id"], self.operator.schema)

    def collect_reports(self, *reports, window_end=WINDOW_END):
        """A batch of (title, text) reports whose pages are gone."""
        published = format_datetime(datetime.fromisoformat(window_end) - timedelta(hours=8), usegmt=True)
        entries = ""
        for number, (title, text) in enumerate(reports):
            url = f"{SITE}/{number}"
            self.model.answers[url] = [(404, b"", {})]
            entries += (
                f"<item><guid>{url}</guid><title>{escape(title)}</title><link>{url}</link>"
                f"<description>{escape(text)}</description><pubDate>{published}</pubDate></item>"
            )
        body = f'<rss version="2.0"><channel><title>Synthetic</title>{entries}</channel></rss>'.encode()
        self.operator.site.answers["/items.xml"] = (200, body, {})
        self.operator.write_registry('[[sources]]\nid = "items"\nroute = "rss"\nurl = "SITE/items.xml"\n')
        return self.operator.run(window_end)["batch_id"]

    def summaries(self, analysis_id):
        rows = open_records(test_records.DSN, analysis_id, self.operator.schema)["records"]
        return {row["number"]: row["summary"] for row in rows}


class EventTests(GroupingCase):
    def test_labelled_reports_become_events_without_false_merges(self):
        labels = {report["text"]: report for report in LABELLED["reports"]}
        ambiguous = {frozenset(pair) for pair in LABELLED["ambiguous"]}
        *disputing, dispute = LABELLED["disagreement"]

        def compare(pair):
            one, other = (labels[pair[side]["summary"]] for side in ("report", "other_report"))
            keys = {one["key"], other["key"]}
            if one["event"] == other["event"]:
                return same(disagreement=dispute if keys == set(disputing) else "")
            return same("Both name the storm or the power cut.") if keys in ambiguous else different()

        self.model.compare = compare
        analysis_id = self.analyse(self.collect_reports(*((row["title"], row["text"]) for row in LABELLED["reports"])))
        result = self.open(self.run_grouping(analysis_id))

        keys = {number: labels[summary]["key"] for number, summary in self.summaries(analysis_id).items()}
        events = {row["key"]: row["event"] for row in LABELLED["reports"]}
        expected = {frozenset(pair) for pair in combinations(events, 2) if events[pair[0]] == events[pair[1]]}
        compared = {frozenset((keys[row["number"]], keys[int(row["other"])])) for row in result["comparisons"]}
        members = [[keys[member["number"]] for member in event["members"]] for event in result["events"]]
        merged = {frozenset(pair) for event in members for pair in combinations(event, 2)}
        self.assertEqual(len(keys), len(events))
        self.assertEqual(
            {
                "missed candidates": (expected | ambiguous) - compared,
                "false merges": merged - expected,
                "missed matches": expected - merged,
            },
            dict.fromkeys(("missed candidates", "false merges", "missed matches"), set()),
        )
        # Similar titles were compared and told apart, and most pairs were never worth a request.
        self.assertIn(frozenset(("rates-synthland", "rates-examplia")), compared)
        self.assertIn(frozenset(("strike-port", "strike-rail")), compared)
        self.assertLess(len(compared), len(events) * (len(events) - 1) / 4)

        by_key = {key: event for event, group_keys in zip(result["events"], members) for key in group_keys}
        uncertain = {key: {keys[number] for number in event["uncertain_matches"]} for key, event in by_key.items()}
        self.assertEqual(
            {key: others for key, others in uncertain.items() if others},
            {"storm": {"storm-and-outage"}, "outage": {"storm-and-outage"}, "storm-and-outage": {"storm", "outage"}},
        )
        (disagreement,) = by_key["bridge-wire"]["disagreements"]
        self.assertEqual({keys[number] for number in disagreement["numbers"]}, set(disputing))
        self.assertEqual(disagreement["text"], dispute)
        # A syndicated copy stays a member with its own link, and names the report it repeats.
        first, copy = by_key["quake-wire"]["members"]
        self.assertEqual((first["copy_of"], copy["copy_of"]), (None, first["number"]))
        self.assertNotEqual(first["citation_url"], copy["citation_url"])
        self.assertEqual({member["copy_of"] for member in by_key["bridge-wire"]["members"]}, {None})
        (asked,) = [event for event in self.model.events if event["disagreements"]]
        self.assertEqual((asked["disagreements"], len(asked["reports"])), ([dispute], 3))

    def test_a_revision_updates_the_published_event_and_a_new_period_is_a_new_event(self):
        self.operator.write_registry('[[sources]]\nid = "cpi"\nroute = "bls_cpi"\nurl = "SITE/bls_cpi.json"\n')
        self.model.compare = judge_consumer_prices
        self.model.score = lambda event: (
            scored(8, reason="A revised official figure.") if event["novelty"] == "update"
            else scored(7, reason="The newest official figure.")
        )
        analysis_id = self.analyse(self.operator.run()["batch_id"])
        summaries = self.summaries(analysis_id)
        result = self.open(self.run_grouping(analysis_id, JANUARY))

        january, february = sorted(result["events"], key=lambda event: event["rank"])
        self.assertEqual(
            [
                (event["novelty"], event["outcome"], event["importance"], event["reason"])
                for event in (january, february)
            ],
            [
                ("update", "selected", 8, "A revised official figure."),
                ("new", "selected", 7, "The newest official figure."),
            ],
        )
        self.assertEqual((january["event_id"], january["previous_event_ids"]), ("cpi-january", ["cpi-january"]))
        self.assertEqual(january["changes"], [REVISION])
        self.assertEqual(
            {("Revised" in summaries[member["number"]], member["novelty"]) for member in january["members"]},
            {(False, "repeat"), (True, "update")},
        )
        self.assertNotEqual(february["event_id"], "cpi-january")
        self.assertEqual((february["previous_event_ids"], len(february["members"])), ([], 1))
        reasons = {row["reason"] for row in result["comparisons"] if row["historical"]}
        self.assertIn("February is another reporting period.", reasons)

        # The same batch again, once the revision is published: nothing about January is left to tell.
        self.model.events.clear()
        again = self.open(self.run_grouping(analysis_id, {**JANUARY, "summary": REVISION}))
        by_novelty = {event["novelty"]: event for event in again["events"]}
        self.assertEqual(set(by_novelty), {"repeat", "new"})
        repeat = by_novelty["repeat"]
        self.assertEqual((repeat["event_id"], repeat["outcome"], repeat["rank"]), ("cpi-january", "repeat", None))
        self.assertEqual(repeat["reason"], "Both give the same January figure.")
        self.assertEqual((by_novelty["new"]["event_id"], by_novelty["new"]["rank"]), (february["event_id"], 1))
        self.assertEqual([event["novelty"] for event in self.model.events], ["new"])
        self.assertEqual(self.open(result)["history"][0]["summary"], JANUARY["summary"])

    def test_what_a_repeat_adds_to_an_older_published_event_is_no_change(self):
        repeat = ("Index revised", "The synthetic index for January was revised to 101.0.")
        update = ("Index revised again", "The synthetic index for January was revised to 101.0 and then to 102.0.")
        published = [
            {**JANUARY, "event_id": "first", "summary": "The synthetic index for January was 100.9."},
            {**JANUARY, "event_id": "revision", "summary": repeat[1]},
        ]

        def compare(pair):
            if "published_event" not in pair:
                return same()
            if "102.0" in pair["report"]["summary"]:
                return same(novelty="update", change="Revised to 102.0.")
            if "100.9" in pair["published_event"]["summary"]:
                return same(novelty="update", change="Revised to 101.0.")
            return same(novelty="repeat")

        self.model.compare = compare
        for reports, novelty, changes in (
            ([repeat], "repeat", []), ([repeat, update], "update", ["Revised to 102.0."]),
        ):
            with self.subTest(novelty):
                self.model.events.clear()
                analysis_id = self.analyse(self.collect_reports(*reports))
                (event,) = self.open(self.run_grouping(analysis_id, *published))["events"]
                self.assertEqual((event["novelty"], event["changes"]), (novelty, changes))
                self.assertEqual([asked["changes"] for asked in self.model.events], [changes] if changes else [])

    def test_the_collected_fixture_becomes_traceable_events_and_every_count_reconciles(self):
        self.script_the_collected_fixture()
        self.model.compare = judge_consumer_prices
        self.model.score = lambda event: scored(
            9 if event["novelty"] == "update" else 4, "bridge" not in event["reports"][0]["summary"]
        )
        batch_id = self.operator.run()["batch_id"]
        analysis_id = self.analyse(batch_id)
        # One answer is no JSON, and then the model cannot be reached while the events are scored.
        self.model.interruptions = {"pairs": [completion("{")], "events": [requests.ConnectionError()] * 3}
        self.run_grouping(analysis_id, JANUARY, exit_code=2)
        self.assertIn("Resume it when the model can be reached", self.errors.getvalue())
        grouping_id = self.errors.getvalue().split()[1]
        self.command(group, "show", grouping_id, exit_code=2)
        compared = self.model.grouping_calls["pairs"]
        self.write_history()  # The run froze the history it started with.
        summary = self.command(group, "resume", grouping_id)
        self.assertEqual(self.model.grouping_calls["pairs"], compared)
        result = self.open(summary)
        self.assertEqual(result["history"], [JANUARY])
        self.assertEqual(result["profile"], {**json.loads(PROFILE.read_text()), "watchlist": []})

        batch = open_batch(test_records.DSN, batch_id, self.operator.schema)
        observations = {(row["source_id"], row["position"]): row for row in batch["observations"]}
        evidence = open_evidence(test_records.DSN, result["evidence_id"], self.operator.schema)
        parts = {part["number"]: part for part in evidence["parts"]}
        analysis = open_records(test_records.DSN, analysis_id, self.operator.schema)
        records = {record["number"]: record for record in analysis["records"]}
        self.assertEqual((result["analysis_id"], result["batch_id"]), (analysis_id, batch_id))
        selected = [event for event in result["events"] if event["outcome"] == "selected"]
        self.assertGreater(len(selected), 1)
        for event in selected:
            self.assertTrue(event["reason"])
            for member in event["members"]:
                record, part = records[member["number"]], parts[member["number"]]
                self.assertEqual((record["outcome"], record["part_id"]), ("ready", member["part_id"]))
                self.assertEqual(part["part_id"], member["part_id"])
                self.assertTrue(record["passages"])
                for passage in record["passages"]:
                    self.assertIn(passage["text"], part["text"])
                observation = observations[member["source_id"], member["position"]]
                self.assertEqual(observation["observation_id"], member["observation_id"])
                self.assertEqual(part["citation_url"], member["citation_url"])
        self.assertEqual(sorted(event["rank"] for event in selected), list(range(1, len(selected) + 1)))
        self.assertEqual(min(selected, key=lambda event: event["rank"])["event_id"], "cpi-january")

        totals = self.totals(summary)
        ready = [number for number, record in records.items() if record["outcome"] == "ready"]
        self.assertEqual(sorted(member["number"] for event in result["events"] for member in event["members"]), ready)
        self.assertEqual(totals["records"], Counter(record["outcome"] for record in records.values()))
        self.assertEqual(sum(totals["members"].values()), totals["records"]["ready"])
        self.assertEqual(totals["events"], len(result["events"]))
        for name in ("outcome", "novelty"):
            counts = totals["outcomes" if name == "outcome" else name]
            self.assertEqual(counts, Counter(event[name] for event in result["events"]))
        self.assertEqual(totals["outcomes"]["not_relevant"], 1)
        self.assertEqual(
            sum(sum(counts.values()) for counts in totals["comparisons"].values()), len(result["comparisons"])
        )
        # Each request the model got is counted once, with the repaired answer and the three failed connections.
        model = totals["model"]
        self.assertEqual(sum(model["compare_reports"]["attempts"].values()), self.model.grouping_calls["pairs"])
        self.assertEqual(sum(model["score_events"]["attempts"].values()), self.model.grouping_calls["events"])
        self.assertEqual(model["compare_reports"]["attempts"]["invalid_json"], 1)
        self.assertEqual(model["score_events"]["attempts"]["transport"], 3)
        self.assertEqual(sum(row["calls"] for row in model.values()), totals["queue"]["outcomes"]["acquired"])
        report = json.loads((self.operator.folder / summary["report"]).read_text())
        self.assertEqual([row["elapsed_seconds"] is None for row in report["invocations"]], [True, False])
        calls = self.model.grouping_calls.copy()
        self.assertEqual(self.command(group, "resume", grouping_id), summary)
        self.assertEqual(self.model.grouping_calls, calls)

    def test_only_the_question_the_model_cannot_answer_stays_open(self):
        reports = [
            ("Bridge opens", "The bridge in Synthville opened on Monday."),
            ("Bridge opens in Synthville", "The new bridge in Synthville opened to traffic on Monday."),
            ("Quake", "An earthquake shook the islands of Examplia."),
            ("Vote", "The council of Mockhaven approved its yearly budget."),
        ]
        published = {**JANUARY, "event_id": "bridge", "title": "Bridge opens", "summary": reports[0][1]}
        broken = {"same_event": "perhaps"}
        analysis_id = self.analyse(self.collect_reports(*reports))

        def compare(pair):
            if not all("bridge" in side["summary"] for side in pair.values() if isinstance(side, dict)):
                return different()
            return broken if "published_event" in pair else same()

        self.model.compare = compare
        self.model.score = lambda event: scored(11 if "Quake" in str(event) else 6)
        result = self.open(self.run_grouping(analysis_id, published))
        titles = {summary: title for title, summary in reports}
        summaries = self.summaries(analysis_id)
        outcomes = {
            titles[summaries[event["members"][0]["number"]]]: (event["novelty"], event["outcome"], event["rank"])
            for event in result["events"]
        }
        self.assertEqual(outcomes["Quake"], ("new", "unresolved", None))
        self.assertEqual(outcomes["Vote"], ("new", "selected", 1))
        # An event is never called new when that could not be checked.
        bridges = [event for event in result["events"] if event["novelty"] == "unknown"]
        self.assertEqual([(event["outcome"], len(event["members"])) for event in bridges], [("unresolved", 2)])

    def votes(self):
        towns = ("Synthville", "Mockhaven", "Testonia", "Fictonia", "Examplia")
        reports = ((town, f"The council of {town} approved a budget.") for town in towns)
        return self.analyse(self.collect_reports(*reports))

    def assert_every_request_is_counted(self, totals):
        for task, name in (("compare_reports", "pairs"), ("score_events", "events"), ("control_request", "control")):
            counts = totals["model"][task]
            self.assertEqual(counts["calls"], self.model.grouping_calls[name], task)
            self.assertEqual(sum(counts["attempts"].values()), self.model.grouping_calls[name], task)

    def test_a_refused_request_is_halved_and_only_what_is_refused_alone_stays_open(self):
        analysis_id = self.votes()
        for status in (400, 413, 422):
            for longest in (2, 0):  # Nothing is answered with 0, not even the first batch, besides the control request.
                with self.subTest(status=status, longest=longest):
                    self.model.grouping_calls.clear()
                    self.model.refuse = lambda name, questions: (
                        (status, b"", {}) if len(questions) > longest or "Mockhaven" in str(questions) else None
                    )
                    summary = self.run_grouping(analysis_id)
                    result = self.open(summary)
                    open_ones = [row for row in result["comparisons"] if row["same_event"] is None]
                    outcomes = Counter(event["outcome"] for event in result["events"])
                    self.assertTrue(open_ones)
                    self.assertEqual(len(open_ones) == len(result["comparisons"]), not longest)
                    self.assertEqual(outcomes, {"selected": 4, "unresolved": 1} if longest else {"unresolved": 5})
                    self.assert_every_request_is_counted(self.totals(summary))

    def test_a_server_that_starts_to_refuse_everything_stops_the_run_until_it_answers_again(self):
        analysis_id = self.votes()
        for name, answered in (("pairs", 0), ("events", 0), ("events", 1)):
            with self.subTest(name=name, answered=answered), mock.patch.object(group, "BATCH_SIZE", 2):
                self.model.grouping_calls.clear()
                self.model.refuse = lambda asked, _: (
                    (400, b"", {}) if self.model.grouping_calls[name] > answered else None
                )
                self.run_grouping(analysis_id, exit_code=2)
                self.assertIn("Resume it when the model can be reached", self.errors.getvalue())
                self.assertEqual(self.model.grouping_calls["control"], 1)
                grouping_id = self.errors.getvalue().split()[1]
                self.command(group, "resume", grouping_id, exit_code=2)
                self.model.refuse = lambda asked, _: None
                summary = self.command(group, "resume", grouping_id)
                self.assertEqual(self.totals(summary)["outcomes"], {"selected": 5})
                self.assert_every_request_is_counted(self.totals(summary))

    def test_any_other_failure_stops_the_run_without_a_control_request(self):
        analysis_id = self.votes()
        failures = [(status, b"", {}) for status in (401, 403, 404, 429, 500, 503)]
        for failure in (*failures, requests.ConnectionError(), requests.ReadTimeout()):
            with self.subTest(failure=str(failure)):
                self.model.refuse = lambda name, _: failure
                self.run_grouping(analysis_id, exit_code=2)
                self.assertIn("Resume it when the model can be reached", self.errors.getvalue())
        self.assertEqual(self.model.grouping_calls["control"], 0)

    def test_an_event_with_more_reports_than_candidates_is_still_one_event(self):
        towns = ("Synthville", "Mockhaven", "Testonia", "Fictonia", "Examplia", "Sampleton", "Dummyford", "Fakebury")
        reports = [("Bridge opens", f"The new bridge opened on Monday, the town of {town} said.") for town in towns]
        analysis_id = self.analyse(self.collect_reports(*reports))
        self.model.compare = lambda pair: same()
        result = self.open(self.run_grouping(analysis_id))
        self.assertEqual([len(event["members"]) for event in result["events"]], [len(towns)])
        self.assertEqual(result["events"][0]["uncertain_matches"], [])

    def test_a_widely_reported_event_is_one_event_alone_and_in_a_large_run(self):
        def compare(pair):
            return same() if all("bridge" in pair[side]["summary"] for side in ("report", "other_report")) else different()

        self.model.compare = compare
        for about_it, others in ((13, 0), (25, 0), (25, 35)):
            with self.subTest(about_it=about_it, others=others):
                reports = [
                    *(("Bridge opens", f"The bridge opened on Monday, Town{n} said.") for n in range(about_it)),
                    *((f"Vote {n}", f"The council of Mockhaven{n} approved budget{n}.") for n in range(others)),
                ]
                result = self.open(self.run_grouping(self.analyse(self.collect_reports(*reports))))
                sizes = sorted(len(event["members"]) for event in result["events"])
                self.assertEqual(sizes, [1] * others + [about_it])

    def test_a_chain_is_completed_or_gets_only_its_most_similar_pairs(self):
        def matched(*sizes):
            """The pairs asked in chains of these sizes, in which each report matched only the next one."""
            starts = [sum(sizes[:number]) for number in range(len(sizes))]
            reports = {
                number: {"title": f"Chain{chain}", "summary": f"Report{number}", "link": f"{SITE}/{number}"}
                for chain, (start, size) in enumerate(zip(starts, sizes)) for number in range(start, start + size)
            }
            links = {
                (number, number + 1): same()
                for start, size in zip(starts, sizes) for number in range(start, start + size - 1)
            }
            asked = group.Candidates(reports, []).inside_chains(links)
            self.assertEqual(len(asked), len({*asked}))
            return Counter(sum(number >= start for start in starts) for number, _ in asked), sum(sizes)

        def open_pairs(size):
            return size * (size - 1) // 2 - (size - 1)

        # A chain can use what the whole run may ask, not only what its own reports add.
        asked, _ = matched(32, *[1] * 168)
        self.assertEqual(asked, {1: open_pairs(32)})
        # The small chains are finished, and the one that does not fit gets no more than its share of the first pairs.
        asked, reports = matched(100, 10, 10)
        self.assertEqual((asked[2], asked[3]), (open_pairs(10), open_pairs(10)))
        self.assertLessEqual(asked[1], group.CANDIDATES_PER_REPORT * reports)

    def test_reports_that_differ_but_match_one_published_event_get_ids_of_their_own(self):
        reports = [
            ("Bridge opens", "The bridge in Synthville opened on Monday."),
            ("Bridge closes", "The bridge in Synthville closed on Monday."),
        ]
        published = {**JANUARY, "event_id": "bridge", "title": "Bridge", "summary": "The Synthville bridge is ready."}
        analysis_id = self.analyse(self.collect_reports(*reports))
        self.model.compare = lambda pair: (
            same(novelty="update", change=pair["report"]["summary"]) if "published_event" in pair else different()
        )
        events = self.open(self.run_grouping(analysis_id, published))["events"]
        self.assertEqual([event["previous_event_ids"] for event in events], [["bridge"], ["bridge"]])
        self.assertEqual(len({"bridge", *(event["event_id"] for event in events)}), 3)

    def test_an_event_published_from_the_same_batch_does_not_share_its_id(self):
        reports = [
            ("Bridge opens", "The bridge in Synthville opened on Monday."),
            ("Bridge closes", "The bridge in Synthville closed on Monday."),
        ]
        analysis_id = self.analyse(self.collect_reports(*reports))
        self.model.compare = lambda pair: same()
        (event,) = self.open(self.run_grouping(analysis_id))["events"]
        published_id = event["event_id"]
        first = self.summaries(analysis_id)[event["members"][0]["number"]]
        published = {
            **JANUARY, "event_id": published_id, "title": "Bridge", "summary": "The Synthville bridge is ready.",
        }

        def match_history(*summaries):
            return lambda pair: (
                same(novelty="update", change="It is ready.")
                if "published_event" in pair and pair["report"]["summary"] in summaries
                else different()
            )

        (second,) = {text for _, text in reports} - {first}
        self.model.compare = match_history(second)
        new, continued = self.open(self.run_grouping(analysis_id, published))["events"]
        self.assertEqual((new["previous_event_ids"], continued["previous_event_ids"]), ([], [published_id]))
        self.assertEqual(continued["event_id"], published_id)
        self.assertNotEqual(new["event_id"], published_id)

        self.model.compare = match_history(first, second)
        events = self.open(self.run_grouping(analysis_id, published))["events"]
        self.assertEqual([event["previous_event_ids"] for event in events], [[published_id]] * 2)
        self.assertEqual(len({published_id, *(event["event_id"] for event in events)}), 3)

    def test_changed_settings_do_not_resume_a_grouping_and_a_bad_file_starts_none(self):
        analysis_id = self.analyse(self.collect_reports(("Vote", "The council approved its budget.")))
        self.model.interruptions = {"events": [KeyboardInterrupt()]}
        with self.assertRaises(KeyboardInterrupt):
            self.run_grouping(analysis_id)
        grouping_id = self.errors.getvalue().split()[1]
        for name, change in {
            "model": mock.patch.dict(os.environ, {"NEWS_LLM_MODEL": "another"}),
            "prompt": mock.patch.dict(group.PROMPTS, {"score_events": "Another prompt"}),
            "rules": mock.patch.object(group, "RULES_VERSION", group.RULES_VERSION + 1),
        }.items():
            with self.subTest(name), change:
                self.command(group, "resume", grouping_id, exit_code=2)
                self.assertIn("changed since this grouping started", self.errors.getvalue())
        for name, stories in {"twice": [JANUARY, JANUARY], "no sources": [{**JANUARY, "sources": None}]}.items():
            with self.subTest(name):
                self.run_grouping(analysis_id, *stories, exit_code=2)
                self.assertIn("The history", self.errors.getvalue())


if __name__ == "__main__":
    unittest.main()

class WatchTests(GroupingCase):
    def test_auckland_boundaries(self):
        profile = group.load_profile(PROFILE)
        for cutoff, count in [
            ("2026-12-30T10:59:59Z", 0), ("2026-12-30T11:00:00Z", 1),
            ("2027-01-31T10:59:59Z", 1), ("2027-01-31T11:00:00Z", 0),
        ]:
            self.assertEqual(len(group.edition_profile(profile, cutoff)["watchlist"]), count)
        profile["watchlist"][0]["end"] = "2025-01-01"
        with self.assertRaises(ValueError):
            group.edition_profile(profile, cutoff)

    def test_watch_breaks_ties_only(self):
        batch = self.collect_reports(
            ("Markets", "The exchange changed trading hours."),
            ("Coalition", "Two parties signed a coalition agreement."),
            ("Storm", "A storm forced an evacuation."),
            window_end="2027-01-02T14:00:00+00:00",
        )
        self.model.compare = lambda pair: different("Separate events.")
        def vote(event):
            title = event["id"]
            return {**scored(9 if title == "e3" else 7),
                    "watch": "nz-government-formation" if title == "e2" else None}
        self.model.score = vote
        summary = self.run_grouping(self.analyse(batch))
        rows = self.open(summary)["events"]
        self.assertEqual([row["rank"] for row in rows], [3, 2, 1])
