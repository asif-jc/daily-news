"""Article records, from the collected batch and its evidence to what a later process reads, with a scripted model."""

import contextlib
import io
import json
import os
import re
import socket
import time
import unittest
from collections import Counter
from unittest import mock

import requests

from daily_news import analyse, retrieve
from daily_news.storage import batches
from daily_news.curation import model
from daily_news.storage.evidence import open_evidence
from daily_news.storage.records import open_records
from tests.collector_fixture import Operator, disposable_database
from tests.curation.test_model import URL, completion
from tests.collection.test_retrieval import SITE, FakeTransport, feed, page

CLAIM = (
    "The synthetic minister said the bridge would open in June, but the builder has not confirmed the date. "
    "The minister was speaking to reporters on Monday after a visit to the site, where work began two years ago. "
    "The invented town has asked for a written timetable and expects an answer from the builder within a week."
)
INFLATION = (
    "Synthetic consumer prices rose 2.4 percent in the 12 months to February 2026, the statistics office said. "
    "On a monthly basis they rose 0.2 percent, seasonally adjusted. "
    "The February figures are preliminary, and the office will publish final figures with the March release."
)
SETTINGS = {"NEWS_LLM_BASE_URL": URL.removesuffix("/chat/completions"), "NEWS_LLM_MODEL": "synthetic"}


def setUpModule():
    global DATABASE, DSN
    DATABASE = disposable_database()
    DSN = DATABASE.__enter__()
    if DSN is None:
        raise unittest.SkipTest("Set NEWS_TEST_DATABASE_URL, or install PostgreSQL")


def tearDownModule():
    # pytest runs this, but no module cleanups.
    DATABASE.__exit__(None, None, None)


def draft(summary, **fields):
    return {"summary": summary, "topics": ["Economy"], "geography": ["Global"], "passages": ["p1"], **fields}


def review(reason="", **checks):
    return {**dict.fromkeys(analyse.REVIEW_CHECKS, True), **checks, "reason": reason}


class ScriptedModel(FakeTransport):
    """Also answers as the model. `drafts` and `reviews` hold the answers in turn for each text an item contains.

    An answer is an object, which gets the item's ID, or a whole response, or an exception. Any other item gets its
    first passage as the draft, and an approval.
    """

    def __init__(self):
        super().__init__()
        self.drafts, self.reviews, self.asked = {}, {}, []

    def send(self, adapter, request, **options):
        if request.url == URL:
            sent = json.loads(request.body)
            question = json.loads(sent["messages"][1]["content"])
            is_review = sent["messages"][0]["content"] == analyse.REVIEW_PROMPT
            self.asked.append(("review" if is_review else "draft", question))
            item, scripts = question["item"], self.reviews if is_review else self.drafts
            answers = next((scripts[text] for text in scripts if text in json.dumps(item)), None)
            answer = answers.pop(0) if answers else review() if is_review else draft(item["passages"][0]["text"])
            self.answers[URL] = [
                completion(json.dumps({"id": item["id"], **answer})) if isinstance(answer, dict) else answer
            ]
        return super().send(adapter, request, **options)

    def questions(self, task, text):
        return [question for asked, question in self.asked if asked == task and text in json.dumps(question["item"])]


class PipelineCase(unittest.TestCase):
    """The components run as commands, with a scripted model. tests/test_events.py uses it too."""

    model_class = ScriptedModel

    def setUp(self):
        self.operator = Operator(DSN)
        self.addCleanup(self.operator.close)
        self.model = scripted = self.model_class()
        for patch in (
            mock.patch.object(requests.adapters.HTTPAdapter, "send", lambda *a, **k: scripted.send(*a, **k)),
            mock.patch.object(socket, "getaddrinfo", scripted.look_up),
            mock.patch.object(model.time, "sleep"),
            mock.patch.dict(os.environ, {"NEWS_DATABASE_URL": DSN, **SETTINGS}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        hosts = ["publisher.example", "stories.example", "docs.example", "github.com"]
        (self.operator.folder / "evidence.toml").write_text(f"approved_hosts = {json.dumps(hosts)}")

    def command(self, component, *arguments, exit_code=0):
        self.errors = io.StringIO()
        with (
            contextlib.chdir(self.operator.folder),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(self.errors),
        ):
            code = component.main(["--schema", self.operator.schema, *arguments])
        self.assertEqual(code, exit_code, self.errors.getvalue())
        return json.loads(output.getvalue()) if output.getvalue() else None

    def collect(self, *texts):
        """A batch whose items have only these excerpts, because their pages are gone."""
        items = [(f"{SITE}/{number}", text) for number, text in enumerate(texts)]
        self.model.answers.update({url: [(404, b"", {})] for url, _ in items})
        self.operator.site.answers["/items.xml"] = (200, feed(items), {})
        self.operator.write_registry('[[sources]]\nid = "items"\nroute = "rss"\nurl = "SITE/items.xml"\n')
        return self.operator.run()["batch_id"]

    def retrieve(self, batch_id):
        return self.command(retrieve, "run", batch_id, "--config", "evidence.toml")["evidence_id"]

    def run_analysis(self, evidence_id):
        summary = self.command(analyse, "run", evidence_id)
        return summary, open_records(DSN, summary["analysis_id"], self.operator.schema)["records"]

    def totals(self, summary):
        return json.loads((self.operator.folder / summary["report"]).read_text())["totals"]

    def script_the_collected_fixture(self):
        """What the pages of the recorded batch hold, and what the model first gets wrong. Returns its good answers."""
        self.model.answers = {
            "https://stories.example/5": [page(CLAIM)],
            "https://stories.example/3": [page(INFLATION)],
            SITE + "/shared": [(404, b"", {})],
            SITE + "/note": [(404, b"", {})],
        }
        attributed = "The synthetic minister said the bridge would open in June; the builder has not confirmed the date."
        measured = (
            "Preliminary figures show synthetic consumer prices rose 2.4 percent in the 12 months to February 2026,"
            " the statistics office said."
        )
        revised = "The synthetic index for January 2026 was revised to 101.000."
        thin = "The excerpt only says which desk told the story."
        self.model.drafts = {
            "the bridge": [draft("The bridge will open in June."), draft(attributed, topics=["Politics"])],
            "consumer prices": [draft("Consumer prices rose 2.4."), draft(measured)],
            "footnotes: Revised": [draft(revised)],
            "As told by": [{"inadequate": thin}, {"inadequate": thin}],
        }
        self.model.reviews = {
            "the bridge": [review("'will open' is the minister's claim", attribution=False, certainty=False)],
            "consumer prices": [review("2.4 has no unit or period", units=False, reporting_period=False)],
        }
        return attributed, measured, revised, thin


class RecordTests(PipelineCase):
    def reviews(self, analysis_id):
        with batches.connect(DSN, self.operator.schema) as connection:
            return connection.execute(
                "SELECT number, draft, review, approved FROM analysis_reviews WHERE analysis_id = %s ORDER BY review_id",
                (analysis_id,),
            ).fetchall()

    def test_the_collected_fixture_becomes_reviewed_records(self):
        attributed, measured, revised, thin = self.script_the_collected_fixture()
        evidence_id = self.retrieve(self.operator.run()["batch_id"])
        evidence = open_evidence(DSN, evidence_id, self.operator.schema)
        summary, rows = self.run_analysis(evidence_id)

        parts = {part["number"]: part for part in evidence["parts"] if part["outcome"] != "skipped"}
        self.assertEqual([row["number"] for row in rows], list(parts))
        self.assertEqual([row["part_id"] for row in rows], [part["part_id"] for part in parts.values()])
        ready = {row["summary"]: row for row in rows if row["outcome"] == "ready"}
        self.assertLessEqual({attributed, measured, revised}, set(ready))
        self.assertEqual(ready[attributed]["topics"], ["Politics"])
        self.assertEqual(ready[measured]["passages"], [{"passage_id": "p1", "text": INFLATION}])
        self.assertEqual(ready[measured]["citation_url"], "https://stories.example/3")
        self.assertIn("value: 101.000", ready[revised]["passages"][0]["text"])
        self.assertEqual(
            sorted((row["source_id"], row["outcome"], row["reason"]) for row in rows if row["outcome"] != "ready"),
            [
                ("markets", "unavailable", "HTTP 404"),
                ("markets", "unavailable", thin),
                ("world", "unavailable", thin),
            ],
        )
        # The draft and the separate review both read all that was retained, and a revision reads the objection.
        for text in (CLAIM, INFLATION):
            for task in ("draft", "review"):
                first, second = self.model.questions(task, text)
                self.assertEqual(first["item"]["passages"], [{"passage_id": "p1", "text": text}])
                self.assertEqual(second["item"], first["item"])
        self.assertEqual(self.model.questions("draft", INFLATION)[1]["reviewer_reason"], "2.4 has no unit or period")
        totals = self.totals(summary)
        self.assertEqual(totals["outcomes"], {"ready": 12, "unavailable": 3})
        self.assertEqual(totals["reviews"], {"approved": 12, "rejected": 2})

    def test_unusable_answers_and_rejected_claims_stay_out_of_the_ready_set(self):
        no_json, cut = completion('{"summary": '), completion('{"summary": "Cut', "length")
        self.model.drafts = {
            "Malformed": [no_json, no_json],
            "Truncated": [cut, cut],
            "Unreachable": [requests.ConnectionError()] * 3,
            "Mistaken": [draft("Another item", id="another"), draft("Another item", id="another")],
            "Uncited": [draft("The citation is repaired.", passages=["p2"]), draft("The citation is repaired.")],
            "Rejected": [draft("The first is rejected."), draft("The second is too.")],
            "Unreviewed": [draft("Unreviewed.")],
        }
        self.model.reviews = {
            "Rejected": [review("the first is unclear", supported=False), review("the second too", supported=False)],
            "Unreviewed": [{"supported": True}, {**review(), "units": "yes"}],
        }
        texts = (
            "Malformed.", "Truncated.", "Unreachable.", "Mistaken.", "Uncited at first. The citation is repaired.",
            "Rejected twice. The first is rejected. The second is too.", "Unreviewed.", "Plain.",
        )
        summary, rows = self.run_analysis(self.retrieve(self.collect(*texts)))
        # A record that is not ready has no text of its own, so the evidence tells which item it is.
        parts = open_evidence(DSN, summary["evidence_id"], self.operator.schema)["parts"]
        names_by_number = {part["number"]: re.match(r"\w+", part["text"])[0] for part in parts}
        records = {names_by_number[row["number"]]: row for row in rows}

        def no_answer(task, outcome):
            return "failed", f"The model gave no usable answer for {task}: {outcome}", None

        self.assertEqual(
            {name: (row["outcome"], row["reason"], row["summary"]) for name, row in records.items()},
            {
                "Malformed": no_answer("draft_record", "invalid_json"),
                "Truncated": no_answer("draft_record", "truncated"),
                "Unreachable": no_answer("draft_record", "transport"),
                "Mistaken": no_answer("draft_record", "failed_validation"),
                "Uncited": ("ready", None, "The citation is repaired."),
                "Rejected": ("needs_review", "the second too", None),
                "Unreviewed": no_answer("review_record", "failed_validation"),
                "Plain": ("ready", None, "Plain."),
            },
        )
        self.assertIn("passages must be", self.model.questions("draft", "Uncited")[1]["problem"])
        self.assertEqual(
            [(row["draft"]["summary"], row["approved"]) for row in self.reviews(summary["analysis_id"])
             if row["number"] == records["Rejected"]["number"]],
            [("The first is rejected.", False), ("The second is too.", False)],
        )
        totals = self.totals(summary)
        self.assertEqual(totals["reviews"], {"approved": 2, "rejected": 2})
        self.assertEqual(
            totals["model"]["draft_record"]["attempts"],
            {"invalid_json": 2, "truncated": 2, "transport": 3, "failed_validation": 3, "ok": 5},
        )
        self.assertEqual(totals["model"]["review_record"]["attempts"], {"ok": 4, "failed_validation": 2})
        self.assertEqual(totals["queue"]["outcomes"], {"acquired": 19})

    def test_an_answer_that_is_empty_once_cleaned_is_asked_for_again(self):
        self.model.drafts = {
            "No reason": [{"inadequate": "\0"}, draft("The reason is repaired.")],
            "No summary": [draft("\0"), draft("The summary is repaired.")],
        }
        texts = ("No reason at first. The reason is repaired.", "No summary at first. The summary is repaired.")
        summary, rows = self.run_analysis(self.retrieve(self.collect(*texts)))
        self.assertEqual(
            sorted((row["outcome"], row["summary"]) for row in rows),
            [("ready", "The reason is repaired."), ("ready", "The summary is repaired.")],
        )
        attempts = self.totals(summary)["model"]["draft_record"]["attempts"]
        self.assertEqual(attempts, {"failed_validation": 2, "ok": 2})

    def test_an_answer_nested_too_deeply_is_asked_for_again_and_does_not_stop_the_others(self):
        brackets = "[" * 1500 + "]" * 1500
        try:
            json.loads(brackets)
            outcome, problem = "failed_validation", "nested too deeply"
        except RecursionError:  # Python 3.11 already refuses it as JSON.
            outcome, problem = "invalid_json", "invalid_json"

        def nested(name):
            # Written by hand, because the encoder has a limit of its own.
            item_id = next(part["part_id"] for part in parts if part["text"].startswith(name))[:12]
            answer = json.dumps({"id": item_id, **draft(name)})[:-1]
            return completion(f'{answer}, "extra": {brackets}}}')

        evidence_id = self.retrieve(self.collect("Deep once. It is repaired.", "Deep twice.", "Plain."))
        parts = open_evidence(DSN, evidence_id, self.operator.schema)["parts"]
        self.model.drafts = {
            "Deep once": [nested("Deep once"), draft("Deep once. It is repaired.")],
            "Deep twice": [nested("Deep twice"), nested("Deep twice")],
        }
        summary, rows = self.run_analysis(evidence_id)
        self.assertCountEqual(
            [(row["outcome"], row["summary"]) for row in rows],
            [("ready", "Deep once. It is repaired."), ("failed", None), ("ready", "Plain.")],
        )
        self.assertIn(problem, self.model.questions("draft", "Deep once")[1]["problem"])
        attempts = self.totals(summary)["model"]["draft_record"]["attempts"]
        self.assertEqual(attempts, {outcome: 3, "ok": 2})

    def test_an_approving_review_does_not_let_an_invented_name_or_role_into_a_fallback(self):
        invented = "Transport Minister Alex Synthname said the bridge would open."
        figures = "Synthname said prices rose 2.4 percent in the 12 months to February 2026. The figure is preliminary."
        self.model.drafts = {
            "bridge": [draft(invented), draft("Synthname said the bridge would open.")],
            "tunnel": [draft("Alex Synthname said the tunnel would open.")] * 2,
            "harbour": [draft("Harbour minister Synthname spoke."), {"inadequate": "What was said is missing"}],
            "prices": [draft(figures.replace(" The", "\n  The"))],
        }
        texts = (
            "Synthname said the bridge would open. The builder has not confirmed it.",
            "Synthname said the tunnel would open.",
            "Synthname spoke at the harbour.",
            f"The office published its report. {figures} More follows in March.",
        )
        summary, rows = self.run_analysis(self.retrieve(self.collect(*texts)))  # Every review approves.
        self.assertCountEqual(
            [(row["outcome"], row["summary"] and " ".join(row["summary"].split())) for row in rows],
            [
                ("ready", "Synthname said the bridge would open."),
                ("failed", None),
                ("unavailable", None),
                ("ready", figures),
            ],
        )
        self.assertIn("copied word for word", self.model.questions("draft", "bridge")[1]["problem"])
        self.assertEqual(self.totals(summary)["reviews"], {"approved": 2})  # An invention never reaches the review.

    def test_a_queue_timeout_has_its_own_outcome_and_the_next_analysis_tries_again(self):
        evidence_id = self.retrieve(self.collect("Plain."))
        with (
            batches.connect(DSN, self.operator.schema) as other_call,
            mock.patch.dict(os.environ, {"NEWS_LLM_QUEUE_TIMEOUT_SECONDS": "0.05"}),
        ):
            model._take_turn(other_call, 1)
            summary, (row,) = self.run_analysis(evidence_id)
        self.assertEqual((row["outcome"], row["summary"]), ("queue_timeout", None))
        self.assertEqual(self.model.asked, [])
        totals = self.totals(summary)
        self.assertEqual((totals["outcomes"], totals["queue"]["outcomes"]), ({"queue_timeout": 1},) * 2)

        _, (row,) = self.run_analysis(evidence_id)
        self.assertEqual((row["outcome"], row["reused_from"]), ("ready", None))

    def test_a_resumed_analysis_keeps_its_evidence_and_a_new_one_reads_the_newer_version(self):
        batch_id = self.collect("Alpha.", "Beta.", "Gamma.")
        first_evidence = self.retrieve(batch_id)
        order = [part["text"] for part in open_evidence(DSN, first_evidence, self.operator.schema)["parts"]]
        self.model.reviews = {order[1]: [KeyboardInterrupt()]}
        with self.assertRaises(KeyboardInterrupt):
            self.command(analyse, "run", first_evidence)
        analysis_id = self.errors.getvalue().split()[1]
        self.command(analyse, "show", analysis_id, exit_code=2)

        self.model.answers[f"{SITE}/{['Alpha.', 'Beta.', 'Gamma.'].index(order[0])}"] = [page(INFLATION)]
        second_evidence = self.retrieve(batch_id)
        self.assertNotEqual(first_evidence, second_evidence)

        def calls():
            texts = Counter(question["item"]["passages"][0]["text"] for _, question in self.model.asked)
            self.model.asked.clear()
            return texts

        self.assertEqual(calls(), {order[0]: 2, order[1]: 2})
        resumed = self.command(analyse, "resume", analysis_id)
        self.assertEqual(calls(), {order[1]: 2, order[2]: 2})
        result = open_records(DSN, analysis_id, self.operator.schema)
        self.assertEqual(
            (resumed["analysis_id"], result["evidence_id"], result["evidence_version"]), (analysis_id, first_evidence, 1)
        )
        self.assertEqual([row["summary"] for row in result["records"]], order)
        self.assertEqual(self.command(analyse, "resume", analysis_id), resumed)
        self.assertEqual(calls(), {})

        later, later_rows = self.run_analysis(second_evidence)
        self.assertNotEqual(later["analysis_id"], analysis_id)
        self.assertEqual((later["evidence_id"], later["evidence_version"]), (second_evidence, 2))
        self.assertEqual(sorted(row["summary"] for row in later_rows), sorted([INFLATION, *order[1:]]))
        self.assertEqual(calls(), {INFLATION: 2, order[1]: 2, order[2]: 2})
        self.assertEqual(open_records(DSN, analysis_id, self.operator.schema), result)

        again, again_rows = self.run_analysis(first_evidence)
        self.assertEqual((calls(), again["reused"]), ({}, 3))
        self.assertEqual({row["reused_from"] for row in again_rows}, {analysis_id})
        self.assertEqual([row["summary"] for row in again_rows], order)

    def test_other_model_settings_prompts_or_rules_do_not_reuse_records_or_resume_a_run(self):
        evidence_id = self.retrieve(self.collect("Plain."))
        self.run_analysis(evidence_id)
        changes = {
            "model": mock.patch.dict(os.environ, {"NEWS_LLM_MODEL": "another"}),
            "reasoning": mock.patch.dict(os.environ, {"NEWS_LLM_REASONING_EFFORT": "low"}),
            "prompt": mock.patch.dict(analyse.PROMPTS, {"draft_record": "Another prompt"}),
            "rules": mock.patch.object(analyse, "RULES_VERSION", analyse.RULES_VERSION + 1),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.model.drafts = {"Plain": [KeyboardInterrupt()]}
                with change, self.assertRaises(KeyboardInterrupt):
                    self.command(analyse, "run", evidence_id)
                self.command(analyse, "resume", self.errors.getvalue().split()[1], exit_code=2)
                self.assertIn("changed since this analysis started", self.errors.getvalue())


class PassageTests(unittest.TestCase):
    def test_passages_hold_whole_sentences_and_all_of_the_text(self):
        sentences = [f"Synthetic sentence {number} is {'very ' * 30}long." for number in range(20)]
        passages = analyse.split_passages(" ".join(sentences))
        self.assertGreater(len(passages), 1)
        self.assertEqual(" ".join(passage["text"] for passage in passages), " ".join(sentences))
        self.assertTrue(all(passage["text"].endswith("long.") for passage in passages))


class ExtractTests(unittest.TestCase):
    def accepts(self, summary, *texts, cited=None, basis="fallback"):
        passages = [{"passage_id": f"p{number}", "text": text} for number, text in enumerate(texts, start=1)]
        cited = cited or [passage["passage_id"] for passage in passages]
        item = {"id": "item", "basis": basis, "passages": passages}
        try:
            analyse.check_draft({"id": "item", **draft(summary, passages=cited)}, item)
        except ValueError as error:
            self.assertIn("basis is fallback", str(error))
            return False
        return True

    def test_whole_consecutive_sentences_are_an_extract(self):
        text = "Rain kept falling. Dr. A. Synthson of the U.S. office (USO) said it rose 2.4%. It's over. Work goes on."
        for summary in (
            "Rain kept falling.",
            "Dr. A. Synthson of the U.S. office\n (USO) said it  rose 2.4%.",
            "Rain kept falling. Dr. A. Synthson of the U.S. office (USO) said it rose 2.4%.",
            "It's over. Work goes on.",
            text,
        ):
            with self.subTest(summary):
                self.assertTrue(self.accepts(summary, text))
        for summary, text in (
            ("Rain kept falling.", "Rain kept falling. The minister said the bri..."),
            ("It opened in 2026.", "It opened in 2026. More follows"),
            ("The death toll rose to 1,200.", "The death toll rose to 1,200. More follows"),
            ("The vote passed 61 to 59.", "The vote passed 61 to 59. More follows"),
            ("The town built 2.", "The town built 2. More follows"),
        ):
            with self.subTest(text):
                self.assertTrue(self.accepts(summary, text))

    def test_a_number_can_end_an_excerpt(self):
        for text in (
            "The death toll rose to 1,200.",
            "The council approved a budget of $250,000.",
            "The country recorded new cases of COVID-19.",
            "The vote passed 61 to 59.",
            "The town won 3-2.",
            "Prices rose 2.4.",
        ):
            with self.subTest(text):
                self.assertTrue(self.accepts(text, text))

    def test_a_plural_possessive_is_no_unclosed_quotation(self):
        for text in ("The workers' union voted to strike.", "The workers’ union voted to strike."):
            with self.subTest(text):
                self.assertTrue(self.accepts(text, text))
                # The mark could also close a quotation that began before the excerpt.
                self.assertTrue(self.accepts(f"{text} Work goes on.", f"{text} Work goes on."))
                self.assertFalse(self.accepts("Work goes on.", f"{text} Work goes on."))
        for text in (
            "The workers' union said: 'The plan is safe.",
            "The workers’ union said: ‘The plan is safe.",
            "The workers' union said: \"The plan is safe.",
        ):
            with self.subTest(text):
                self.assertFalse(self.accepts(text, text))

    def test_an_excerpt_with_a_quotation_can_only_be_used_whole(self):
        for text in (
            'Synthson said: "The plan is safe. It will open."',
            "“The plan is safe. It will open,” Synthson said.",
            "The town has ‘new rules’ today. It will open.",
            "The town has 'new rules' today. It will open.",
            "Synthson said: The plan is safe. It will open.",
        ):
            with self.subTest(text):
                self.assertTrue(self.accepts(text, text))
                for part in ("It will open.", "The plan is safe.", text.partition(". ")[0] + "."):
                    self.assertFalse(self.accepts(part, text))
        for text in (
            'Synthson said: "The plan is safe. Residents will not be',
            'Synthson said: "The plan is safe.',
            "Synthson said: ‘The plan is safe.",
            "Synthson said: 'The plan is safe.",
            'The plan is safe." Synthson said: "It will open.',
            "The plan is safe.” Synthson said: “It will open.",
            'The plan is safe. " Synthson said: " It will open.',
        ):
            with self.subTest(text):
                self.assertFalse(self.accepts(text, text))

    def test_anything_else_is_no_extract(self):
        for summary, text in (
            ("Synthson said the bridge will open", "Synthson said the bridge will open if the builder agrees."),
            ("the bridge will open.", "Synthson said the bridge will open."),
            ("Synthson denied it.", "The visitor met Dr. Synthson denied it."),
            ("Synthson said it will open.", "Minister A. Synthson said it will open."),
            ("The plan was dropped by the U.S.", "The plan was dropped by the U.S. Senate."),
            ("It will open.", "Synthson said &quot;the plan is safe. It will open.&quot;"),
            ("Synthson asked.", "Will it open? Synthson asked."),
            ("The plan (Synthson called it safe.", "The plan (Synthson called it safe. Others agree) will go on."),
            ("One bridge rose. Three rose.", "One bridge rose. Two bridges fell. Three rose."),
            ("Two bridges fell. One bridge rose.", "One bridge rose. Two bridges fell."),
            ("The minister said the bri", "Rain kept falling. The minister said the bri"),
            ("The minister said the bri...", "The minister said the bri..."),
            ("The minister said … it opens.", "The minister said … it opens."),
            ("The visitor met Dr.", "The visitor met Dr."),
            ("Prices rose 2.", "Prices rose 2."),
            ("Prices rose $2.", "Prices rose $2."),
            ("said the bridge will open.", "said the bridge will open."),
            ("Bridge opens in June", "Bridge opens in June"),
            ("rain kept falling.", "Rain kept falling."),
        ):
            with self.subTest(summary):
                self.assertFalse(self.accepts(summary, text))

    def test_a_very_long_word_is_checked_quickly(self):
        for word in ("x" * 40_000, "7" * 40_000):
            with self.subTest(word[0]):
                text = f"Synthson read out {word} today. Work goes on."
                started = time.monotonic()
                self.assertTrue(self.accepts("Work goes on.", text))
                self.assertLess(time.monotonic() - started, 2)  # Trying from every character took 20 seconds.

    def test_every_passage_of_an_extract_is_cited(self):
        texts = ("Rain kept falling. The visitor met Dr.", "Synthson at the bridge. Work goes on.")
        both = "The visitor met Dr. Synthson at the bridge."
        self.assertTrue(self.accepts(both, *texts))
        self.assertFalse(self.accepts(both, *texts, cited=["p1"]))
        self.assertFalse(self.accepts("Synthson at the bridge.", *texts))
        self.assertTrue(self.accepts("Work goes on.", *texts, cited=["p2"]))
        self.assertFalse(self.accepts("Work goes on.", *texts, cited=["p1"]))

    def test_other_evidence_can_be_summarised_freely(self):
        for basis in ("article", "direct"):
            with self.subTest(basis):
                self.assertTrue(self.accepts("It may open, he said.", "Synthson said it may open.", basis=basis))


if __name__ == "__main__":
    unittest.main()
