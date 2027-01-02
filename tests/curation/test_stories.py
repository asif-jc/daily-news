"""Stories and their reviews, from the collected batch to the edition a later process reads, with a scripted model."""

import json
import os
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import requests

from daily_news.storage import batches
from daily_news import group, write
from daily_news.storage.evidence import open_evidence
from daily_news.curation.model import prompt_version
from daily_news.delivery.render import edition_date, refresh_label
from daily_news.storage.stories import open_edition, public_snapshot
from tests.curation import test_records
from tests.collector_fixture import WINDOW_END
from tests.publishing_fixture import FakeGmail, publish_and_send, read_html, read_text
from tests.curation.test_events import (
    JANUARY, LABELLED, GroupingCase, GroupingModel, different, judge_consumer_prices, same, scored,
)
from tests.curation.test_model import URL, completion
from tests.collection.test_retrieval import SITE, FakeTransport, page

setUpModule, tearDownModule = test_records.setUpModule, test_records.tearDownModule

STORIES = json.loads((Path(__file__).parents[1] / "fixtures/stories/labelled.json").read_text())
REPORTS = {
    report["key"]: report
    for report in [*LABELLED["reports"], STORIES["thin_report"]]
    if report["event"] in [*STORIES["events"], "harbour"]
}
KEYS = {report["title"]: key for key, report in REPORTS.items()}
CANDIDATE = "Synthetic candidate prompt for the writer."


def approval(reason="", **checks):
    return {**dict.fromkeys(write.STORY_CHECKS, True), **checks, "reason": reason}


def first_words(question):
    """A lead that repeats the start of the first passage."""
    passage = question["passages"][0]
    text = " ".join(passage["text"].split()[:write.SECTION_WORDS["lead"]])
    title = question["sources"][0]["title"]
    return {"sections": {"lead": {"title": title, "text": text, "passages": [passage["id"]]}}}


def judge_labelled(pair):
    one, other = (REPORTS[KEYS[pair[side]["title"]]] for side in ("report", "other_report"))
    *disputing, dispute = LABELLED["disagreement"]
    if one["event"] != other["event"]:
        return different()
    return same(disagreement=dispute if {one["key"], other["key"]} == set(disputing) else "")


def passages_sent(*members, disagreements=(), page_url=None):
    """The sources of an event with these (text, copy_of, novelty) and this page, and the IDs of those that are sent."""
    event = {
        "disagreements": [{"numbers": list(pair), "text": "They differ."} for pair in disagreements],
        "members": [
            {"number": number, "copy_of": copy_of, "novelty": novelty, "citation_url": f"{SITE}/{number}"}
            for number, (_, copy_of, novelty) in enumerate(members, start=1)
        ],
    }
    empty = dict.fromkeys(("source", "title", "published_at", "updated_at", "basis", "part_id"))
    reports = {
        number: {**empty, "page_url": page_url, "text": text, "topics": [], "geography": [], "passages": []}
        for number, (text, _, _) in enumerate(members, start=1)
    }
    sources = write.event_sources(event, reports, "evidence")
    return sources, {passage["source"]["id"] for passage in write.select_passages(sources).values()}


def draft_labelled(question, prompt):
    """The labelled draft of this event, for this prompt and this round, with the passages of the reports it cites."""
    keys = {KEYS[source["title"]]: source["id"] for source in question["sources"]}
    event = REPORTS[next(iter(keys))]["event"]
    drafts = {**STORIES["drafts"], **(STORIES["candidate_drafts"] if prompt == CANDIDATE else {})}
    draft = drafts[event]["rejected" in question]
    if "inadequate" in draft:
        return draft
    return {
        "sections": {
            name: {
                **{field: value for field, value in section.items() if field != "cites"},
                "passages": [keys[key] + "p1" for key in section["cites"]],
            }
            for name, section in draft.items()
        }
    }


def review_labelled(question):
    problem = STORIES["unsupported"].get(question["section"]["text"])
    return approval(problem["reason"], **{problem["check"]: False}) if problem else approval()


class WritingModel(GroupingModel):
    """Also writes and reviews. Either answer can be a whole response or an exception in place of an object."""

    def __init__(self):
        super().__init__()
        self.write, self.review = lambda question, prompt: first_words(question), lambda question: approval()
        self.writing_calls = []

    def send(self, adapter, request, **options):
        messages = json.loads(request.body)["messages"] if request.url == URL else None
        question = json.loads(messages[1]["content"]) if messages else {}
        if "event" not in question:
            return super().send(adapter, request, **options)
        prompt, is_review = messages[0]["content"], "section" in question
        self.writing_calls.append(("review_section" if is_review else "write_story", question))
        answer = self.review(question) if is_review else self.write(question, prompt)
        self.answers[URL] = [completion(json.dumps(answer)) if isinstance(answer, dict) else answer]
        return FakeTransport.send(self, adapter, request, **options)


class StoryTests(GroupingCase):
    maxDiff = None
    model_class = WritingModel

    def group_reports(self, *reports, history=()):
        return self.run_grouping(self.analyse(self.collect_reports(*reports)), *history)["grouping_id"]

    def group_labelled(self):
        self.model.compare, self.model.write, self.model.review = judge_labelled, draft_labelled, review_labelled
        return self.group_reports(*((report["title"], report["text"]) for report in REPORTS.values()))

    def edition(self, summary):
        return open_edition(test_records.DSN, summary["writing_id"], self.operator.schema)

    def report(self, summary):
        return json.loads((self.operator.folder / summary["report"]).read_text())

    def rows(self, query, writing_id):
        with batches.connect(test_records.DSN, self.operator.schema) as connection:
            return connection.execute(query, (writing_id,)).fetchall()

    def assert_expected(self, edition, expected):
        """Each labelled event has the expected outcome, and each section cites exactly the expected reports."""
        parts = {
            part["number"]: part
            for part in open_evidence(test_records.DSN, edition["evidence_id"], self.operator.schema)["parts"]
        }
        events = {event["number"]: event for event in self.open(edition)["events"]}
        keys = {report["text"]: key for key, report in REPORTS.items()}
        found = {}
        for story in [*edition["stories"], *edition["withheld"]]:
            sections = {}
            for section in story.get("sections", []):
                for citation in section["citations"]:
                    part = parts[citation["number"]]
                    self.assertEqual(
                        (citation["part_id"], citation["evidence_id"], citation["url"], citation["text"]),
                        (part["part_id"], edition["evidence_id"], part["citation_url"], part["text"]),
                    )
                sections[section["name"]] = [keys[citation["text"]] for citation in section["citations"]]
            member = events[story["number"]]["members"][0]["number"]
            found[REPORTS[keys[parts[member]["text"]]]["event"]] = {
                **{name: story[name] for name in ("outcome", "omitted", "reason", "revisions")}, "sections": sections,
            }
        self.assertEqual(found, expected)

    def test_labelled_events_become_cited_stories_and_unsupported_material_is_left_out(self):
        edition = self.edition(self.command(write, "run", self.group_labelled()))
        self.assert_expected(edition, STORIES["expected"]["baseline"])

        (bridge,) = [story for story in edition["stories"] if "Footbridge" in story["title"]]
        lead, explanation = bridge["sections"]
        self.assertIn("The fire service said three people were injured; the mayor said five.", lead["text"])
        self.assertEqual(explanation["question"], "Is it known why the bridge collapsed?")
        # The section that was approved at once is not written or reviewed again, and each review is of one section.
        asked = [
            question for task, question in self.model.writing_calls if len(question["event"]["disagreements"]) == 1
        ]
        self.assertEqual(
            [question["section"]["name"] for question in asked if "section" in question],
            ["lead", "significance", "explanation", "lead", "significance"],
        )
        (revision,) = [question for question in asked if "rejected" in question]
        self.assertEqual(set(revision["rejected"]), {"lead", "significance"})
        # A copy is named as one and its text is not offered as a second source.
        (quake,) = [
            question for task, question in self.model.writing_calls
            if task == "write_story" and "earthquake" in question["passages"][0]["text"]
        ]
        self.assertEqual([source["copy_of"] for source in quake["sources"]], [None, "s1"])
        self.assertEqual({passage["id"] for passage in quake["passages"]}, {"s1p1"})

    def test_a_replay_compares_prompts_on_the_same_evidence_and_publishes_no_rejected_draft(self):
        grouping_id = self.group_labelled()
        (self.operator.folder / "candidate.json").write_text(json.dumps({"write_story": CANDIDATE}))
        runs = {
            "baseline": self.command(write, "run", grouping_id),
            "candidate": self.command(write, "run", grouping_id, "--prompts", "candidate.json"),
        }
        result = self.command(write, "compare", *(run["writing_id"] for run in runs.values()))
        expected = {
            "baseline": STORIES["expected"]["baseline"],
            "candidate": {**STORIES["expected"]["baseline"], **STORIES["expected"]["candidate"]},
        }
        versions = {name: result[name]["config"]["prompt_versions"] for name in runs}
        self.assertEqual(
            {name: version["write_story"] for name, version in versions.items()},
            {"baseline": prompt_version(write.WRITE_PROMPT), "candidate": prompt_version(CANDIDATE)},
        )
        self.assertEqual(versions["baseline"]["review_section"], versions["candidate"]["review_section"])
        ids = ("grouping_id", "evidence_id", "evidence_version")
        self.assertEqual(*([result[name][field] for field in ids] for name in runs))
        changed = [
            event_id for event_id, story in result["stories"].items()
            if story["baseline"]["outcome"] != story["candidate"]["outcome"]
        ]
        self.assertEqual(len(changed), 1)
        for name, run in runs.items():
            with self.subTest(name):
                edition, totals = self.edition(run), result[name]["totals"]
                self.assert_expected(edition, expected[name])
                stories = [story[name] for story in result["stories"].values()]
                self.assertEqual(
                    Counter(story["reason"] for story in stories),
                    Counter(story["reason"] for story in expected[name].values()),
                )
                self.assertEqual(totals["outcomes"], Counter(story["outcome"] for story in stories))
                # Every answer is saved with its prompt, and the times add up from request to answer to story.
                answers = self.rows("SELECT * FROM story_answers WHERE writing_id = %s", run["writing_id"])
                self.assertEqual(
                    {(row["task"], row["prompt_version"]) for row in answers},
                    {(task, versions[name][task]) for task in ("write_story", "review_section")},
                )
                verdicts = Counter("approved" if row["approved"] else "rejected" for row in answers if row["section"])
                self.assertEqual(totals["reviews"], verdicts)
                self.assertEqual(totals["revisions"], sum(row["revision"] and not row["section"] for row in answers))
                self.assertEqual(len(answers), sum(task["calls"] for task in totals["model"].values()))
                requests_ms = sum(task["elapsed_ms"] for task in totals["model"].values())
                self.assertLessEqual(requests_ms, sum(row["elapsed_ms"] for row in answers) + len(answers))
                self.assertEqual(totals["elapsed_ms"], sum(story["elapsed_ms"] for story in stories))
                self.assertLessEqual(sum(row["elapsed_ms"] for row in answers), totals["elapsed_ms"] + len(answers))

                snapshot = public_snapshot(edition)
                public = json.dumps(snapshot)
                self.assertEqual(len(snapshot["stories"]), totals["outcomes"]["approved"])
                for text, problem in STORIES["unsupported"].items():
                    self.assertNotIn(text, public)
                    self.assertNotIn(problem["reason"], public)
                for story in edition["withheld"]:
                    self.assertNotIn(story["event_id"], public)

        # Another grouping is other evidence.
        other = self.command(write, "run", self.run_grouping(edition["analysis_id"])["grouping_id"])
        self.command(write, "compare", runs["baseline"]["writing_id"], other["writing_id"], exit_code=2)
        self.assertIn("different groupings", self.errors.getvalue())

    def test_the_collected_fixture_becomes_an_edition_that_can_be_published(self):
        self.script_the_collected_fixture()
        self.model.compare = judge_consumer_prices
        scores = iter([4, 7, 5, 8, 7])
        self.model.score = lambda event: scored(9 if event["novelty"] == "update" else next(scores, 3))
        grouping_id = self.run_grouping(self.analyse(self.operator.run()["batch_id"]), JANUARY)["grouping_id"]

        def write_one(question, prompt):
            answer = first_words(question)
            if question["event"]["novelty"] == "update":
                answer["sections"]["update"] = {
                    "text": question["event"]["changes"][0], "passages": [question["passages"][-1]["id"]],
                }
            return answer

        self.model.write = write_one
        self.model.review = lambda question: (
            approval("It cannot be supported.", supported=False)
            if "bridge" in question["section"]["text"] else approval()
        )
        summary = self.command(write, "run", grouping_id)
        edition, grouping = self.edition(summary), self.open({"grouping_id": grouping_id})
        selected = {event["event_id"]: event for event in grouping["events"] if event["outcome"] == "selected"}
        self.assertEqual({row["event_id"] for row in [*edition["stories"], *edition["withheld"]]}, set(selected))
        self.assertEqual(len(edition["withheld"]), 1)

        snapshot = public_snapshot(edition)
        self.assertEqual(json.loads(json.dumps(snapshot)), snapshot)
        self.assertEqual(snapshot["edition_id"], summary["writing_id"])
        first = snapshot["stories"][0]
        self.assertEqual((first["event_id"], first["featured"]), ("cpi-january", True))
        self.assertEqual([section["name"] for section in first["sections"]], ["lead", "update"])
        placed = [story["featured"] for story in snapshot["stories"]]
        self.assertEqual(placed, sorted(placed, reverse=True))
        self.assertGreater(sum(placed), 1)
        self.assertEqual({story["importance"] >= 7 for story in snapshot["stories"] if story["featured"]}, {True})
        others = [selected[story["event_id"]]["rank"] for story in snapshot["stories"] if not story["featured"]]
        self.assertEqual(others, sorted(others))
        parts = {
            part["part_id"]: part["text"]
            for part in open_evidence(test_records.DSN, edition["evidence_id"], self.operator.schema)["parts"]
        }
        for story, private in zip(snapshot["stories"], edition["stories"], strict=True):
            links = {member["citation_url"] for member in selected[story["event_id"]]["members"]}
            self.assertEqual({source["url"] for source in story["sources"]}, links)
            self.assertTrue(story["title"] and story["topics"])
            for section in story["sections"]:
                self.assertTrue(section["citations"])
                self.assertLessEqual(set(section["citations"]), links)
            for section in private["sections"]:
                for citation in section["citations"]:
                    self.assertIn(citation["text"], parts[citation["part_id"]])

        # The web page and both forms of the email hold that snapshot, and nothing else of the edition.
        gmail = FakeGmail()
        site, message = publish_and_send(self, edition["writing_id"], gmail)
        manifest = json.loads(site["release.json"])
        self.assertEqual((manifest["cutoff_at"], manifest["generated_at"]), (WINDOW_END, edition["committed_at"]))
        html, text = (message.get_body((kind,)).get_content() for kind in ("html", "plain"))
        page_url = f"{SITE}/archive/{edition['writing_id']}.html"
        expected = {
            "date": edition_date(snapshot),
            "stories": [
                {
                    "title": story["title"],
                    "link": f"{page_url}#story-{story['event_id']}",
                    "sections": [
                        (section["question"] or {"lead": None, "update": "What is new"}[section["name"]],
                         section["text"], section["citations"])
                        for section in story["sections"]
                    ],
                }
                for story in snapshot["stories"]
            ],
        }
        self.assertGreater(len(expected["stories"]), 3)
        for name, found in {
            "front page": read_html(site["index.html"], f"{SITE}/index.html"),
            "edition page": read_html(site[f"archive/{edition['writing_id']}.html"], page_url),
            "HTML email": read_html(html, "about:blank"),
            "text email": read_text(text),
        }.items():
            with self.subTest(name):
                label = refresh_label(snapshot) if name.endswith("page") else expected["date"]
                self.assertEqual(found, {**expected, "date": label})
        withheld = edition["withheld"][0]
        private = [edition["evidence_id"], edition["grouping_id"], withheld["event_id"], withheld["reason"]]
        for rendered in (*site.values(), html, text):
            for value in private:
                self.assertNotIn(value, rendered)

        # The same events and evidence give the same edition, with the same IDs in the same order.
        again = public_snapshot(self.edition(self.command(write, "run", grouping_id)))
        self.assertEqual(again["stories"], snapshot["stories"])

    def test_a_reference_comes_from_approved_retrieval_and_is_cited(self):
        self.model.answers[f"{SITE}/earlier"] = [page("The bridge of Synthville was planned in 1990. " * 6)]
        published = {
            "event_id": "bridge", "title": "Bridge", "summary": "The bridge of Synthville is ready.",
            "sources": [
                {"url": url, "published": None} for url in (f"{SITE}/earlier", "https://elsewhere.example/a")
            ],
        }
        self.model.compare = lambda pair: same(novelty="update", change="It opened.")
        grouping_id = self.group_reports(("Bridge", "The bridge of Synthville opened."), history=[published])

        def write_one(question, prompt):
            if question.get("references"):
                return {"references": list(question["references"])}
            answer = first_words(question)
            answer["sections"]["explanation"] = {
                "question": "When was it planned?", "text": "It was planned in 1990.", "passages": ["r1p1"],
            }
            return answer

        self.model.write = write_one
        edition = self.edition(self.command(write, "run", grouping_id))
        (story,) = edition["stories"]
        (citation,) = story["sections"][1]["citations"]
        self.assertEqual((citation["url"], citation["number"]), (f"{SITE}/earlier", None))
        references = open_evidence(test_records.DSN, citation["evidence_id"], self.operator.schema)
        self.assertEqual(story["reference_evidence_id"], references["evidence_id"])
        self.assertEqual((references["batch_id"], references["version"]), (edition["batch_id"], 2))
        errors = {row["page_url"]: row["error"] for row in references["pages"]}
        self.assertEqual(
            errors, {f"{SITE}/earlier": None, "https://elsewhere.example/a": "the address is not approved"}
        )
        self.assertNotIn("https://elsewhere.example/a", self.model.requested)
        (public,) = public_snapshot(edition)["stories"]
        self.assertIn(f"{SITE}/earlier", [source["url"] for source in public["sources"]])

    def test_a_reference_that_is_already_retained_is_not_fetched_again(self):
        batch_id = self.collect_reports(
            ("Vote", f"The council of Mockhaven approved its budget. See {SITE}/1."), ("Plan", "A plan."),
        )
        self.model.answers[f"{SITE}/1"] = [page("The budget of Mockhaven is set once a year by its council. " * 5)]
        grouping_id = self.run_grouping(self.analyse(batch_id))["grouping_id"]
        fetched = self.model.requested.count(f"{SITE}/1")

        def write_one(question, prompt):
            if question.get("references"):
                return {"references": ["r1"]}
            answer = first_words(question)
            if len(question["sources"]) > 1:
                answer["sections"]["lead"]["passages"].append("r1p1")
            return answer

        self.model.write = write_one
        edition = self.edition(self.command(write, "run", grouping_id))
        (vote,) = [story for story in edition["stories"] if story["title"] == "Vote"]
        _, citation = vote["sections"][0]["citations"]
        self.assertEqual((citation["url"], citation["evidence_id"]), (f"{SITE}/1", edition["evidence_id"]))
        self.assertIsNone(vote["reference_evidence_id"])
        self.assertEqual(self.model.requested.count(f"{SITE}/1"), fetched)

    def test_a_copy_that_gives_another_figure_can_be_cited(self):
        text = "The footbridge in Synthville collapsed on Monday morning, and the fire service said the injured were {}."
        self.model.compare = lambda pair: same(disagreement="One says three and the other five.")
        grouping_id = self.group_reports(("Bridge", text.format("three")), ("Bridge", text.format("five")))
        members = self.open({"grouping_id": grouping_id})["events"][0]["members"]
        self.assertEqual(sum(member["copy_of"] is not None for member in members), 1)
        self.command(write, "run", grouping_id)
        _, question = self.model.writing_calls[0]
        self.assertEqual({row["text"] for row in question["passages"]}, {text.format("three"), text.format("five")})

    def test_the_longest_of_nearly_the_same_texts_is_sent_whichever_came_first(self):
        excerpt = "The footbridge in Synthville collapsed on Monday morning, and the fire service closed the road."
        article = f"{excerpt} The council had inspected it in May and found rust on two of its cables."
        other = f"{excerpt} A witness on the river bank heard a loud crack before the deck fell into the water."
        cases = {
            "excerpt first": ([(excerpt, None, "new"), (article, 1, "new")], {"s2"}),
            "article first": ([(article, None, "new"), (excerpt, 1, "new")], {"s1"}),
            "the same text": ([(excerpt, None, "new"), (excerpt, 1, "new")], {"s1"}),
            "two articles with one excerpt": (
                [(excerpt, None, "new"), (article, 1, "new"), (other, 1, "new")], {"s2", "s3"}
            ),
            "only the shorter one is an update": ([(article, None, "new"), (excerpt, 1, "update")], {"s1", "s2"}),
            "both are updates": ([(article, None, "update"), (excerpt, 1, "update")], {"s1"}),
        }
        for name, (members, expected) in cases.items():
            with self.subTest(name):
                sources, sent = passages_sent(*members)
                self.assertEqual(sent, expected)
                self.assertEqual([source["copy_of"] for source in sources], [None, *["s1"] * (len(members) - 1)])

    def test_a_copy_stays_one_unless_it_contradicts_the_report_it_copies(self):
        wire = "The footbridge in Synthville collapsed on Monday morning, and the fire service said the injured were five."
        members = [(wire, None, "new"), (wire, 1, "new"), ("The hospital treated three people.", None, "new")]
        cases = {
            "a third report disputes both": ([(1, 3), (2, 3)], [None, "s1", None]),
            "the copy disputes its own report": ([(1, 2)], [None, None, None]),
        }
        for name, (disagreements, copies) in cases.items():
            with self.subTest(name):
                sources, sent = passages_sent(*members, disagreements=disagreements)
                self.assertEqual([source["copy_of"] for source in sources], copies)
                self.assertEqual(sent, {"s1", "s2", "s3"})

    def test_different_excerpts_that_link_to_the_same_page_are_both_sent(self):
        injured = "Three people were injured when the bridge fell on Monday, officials said."
        inspected = "It had failed an inspection in May."
        _, sent = passages_sent((injured, None, "new"), (inspected, 1, "new"), page_url=f"{SITE}/blocked")
        self.assertEqual(sent, {"s1", "s2"})

    def test_many_report_openings_stay_inside_the_story_budget(self):
        sources = [
            {"id": f"s{number}", "is_sent": True, "text": f"Report {number}: " + "x" * 880, "cited": {"p1"}}
            for number in range(80)
        ]
        passages = write.select_passages(sources)
        self.assertLessEqual(sum(len(passage["text"]) for passage in passages.values()), write.MAX_STORY_CHARACTERS)
        self.assertGreater(len(passages), 1)
        for passage_id, passage in passages.items():
            self.assertEqual(passage_id, passage["source"]["id"] + "p1")
            self.assertEqual(passage["text"], passage["source"]["text"])

    def test_empty_or_overlong_passages_are_not_sent_as_evidence(self):
        self.assertEqual(write.select_passages([]), {})
        for text in ("", "x" * (write.MAX_STORY_CHARACTERS + 1)):
            with self.subTest(length=len(text)):
                source = {"id": "s1", "is_sent": True, "text": text, "cited": set()}
                self.assertEqual(write.select_passages([source]), {})

    def test_a_long_report_keeps_the_passages_its_record_cites(self):
        text = " ".join(f"Sentence {number} of the synthetic report is here." for number in range(300))
        source = {"id": "s1", "is_sent": True, "text": text, "cited": {"p9"}}
        with mock.patch.object(write, "MAX_STORY_CHARACTERS", 2000):
            self.assertEqual(list(write.select_passages([source])), ["s1p1", "s1p9"])

    def test_featured_stories_follow_the_policy_and_the_others_their_rank(self):
        def places(*stories):
            rows = [
                {"number": number, "rank": number, "importance": importance, "topics": [topic]}
                for number, (importance, topic) in enumerate(stories, start=1)
            ]
            placed = write.place_stories(rows, group.FEATURE_POLICY)
            return tuple([row["number"] for row in placed if row["featured"] is wanted] for wanted in (True, False))

        # A new topic goes first when it is at most 1 less important than the best one left.
        self.assertEqual(places((9, "AI"), (9, "AI"), (8, "Science"), (6, "Politics")), ([1, 3, 2], [4]))
        self.assertEqual(places((9, "AI"), (9, "AI"), (7, "Science")), ([1, 2, 3], []))
        self.assertEqual(places(*[(8, "AI")] * 8), ([1, 2, 3, 4, 5, 6], [7, 8]))
        self.assertEqual(places((6, "AI")), ([], [1]))

    def test_a_section_without_a_usable_review_is_never_approved(self):
        grouping_id = self.group_reports(("Vote", "The council of Mockhaven approved its budget."))
        failures = {
            "no answer": completion("{}"), "refused": (400, b"", {}), "no reason": approval(supported=False),
        }
        for name, failure in failures.items():
            with self.subTest(name):
                self.model.review = lambda question: failure
                edition = self.edition(self.command(write, "run", grouping_id))
                self.assertEqual(edition["stories"], [])
                self.assertEqual(edition["withheld"][0]["reason"], "The model gave no usable review")
                self.assertEqual(public_snapshot(edition)["stories"], [])

    def test_an_unusable_draft_is_asked_for_again_and_then_withheld(self):
        grouping_id = self.group_reports(("Vote", "The council of Mockhaven approved its budget."))
        lead = {"title": "Vote", "text": "The council approved its budget.", "passages": ["s1p1"]}
        drafts = {
            "no lead": {},
            "an unknown passage": {"lead": {**lead, "passages": ["s7p1"]}},
            "no passage": {"lead": {**lead, "passages": []}},
            "too long": {"lead": {**lead, "text": "word " * 81}},
            "no question": {"lead": lead, "explanation": {"text": "It did.", "passages": ["s1p1"]}},
            "an update of a new event": {"lead": lead, "update": {"text": "It did.", "passages": ["s1p1"]}},
        }
        for name, sections in drafts.items():
            with self.subTest(name):
                self.model.writing_calls.clear()
                self.model.write = lambda question, prompt: {"sections": sections}
                (withheld,) = self.edition(self.command(write, "run", grouping_id))["withheld"]
                self.assertEqual(withheld["reason"], "The model gave no usable draft")
                self.assertEqual([task for task, _ in self.model.writing_calls], ["write_story"] * 2)

    def test_an_interrupted_writing_resumes_with_its_own_prompts_and_keeps_finished_stories(self):
        grouping_id = self.group_reports(
            ("Vote", "The council of Mockhaven approved its budget."), ("Quake", "An earthquake shook Examplia."),
        )
        (self.operator.folder / "candidate.json").write_text(json.dumps({"write_story": CANDIDATE}))
        prompts = []

        def write_one(question, prompt):
            prompts.append(prompt)
            return first_words(question) if len(prompts) == 1 else requests.ConnectionError()

        self.model.write = write_one
        self.command(write, "run", grouping_id, "--prompts", "candidate.json", exit_code=2)
        self.assertIn("Resume it when the model can be reached", self.errors.getvalue())
        writing_id = self.errors.getvalue().split()[1]
        self.command(write, "show", writing_id, exit_code=2)
        for name, change in {
            "model": mock.patch.dict(os.environ, {"NEWS_LLM_MODEL": "another"}),
            "rules": mock.patch.object(write, "RULES_VERSION", write.RULES_VERSION + 1),
        }.items():
            with self.subTest(name), change:
                self.command(write, "resume", writing_id, exit_code=2)
                self.assertIn("changed since this writing started", self.errors.getvalue())
        self.model.write = lambda question, prompt: prompts.append(prompt) or first_words(question)
        asked = len(prompts)
        summary = self.command(write, "resume", writing_id)
        self.assertEqual((len(prompts) - asked, set(prompts)), (1, {CANDIDATE}))
        self.assertEqual(summary["outcomes"], {"approved": 2})
        report = self.report(summary)
        self.assertEqual([row["elapsed_seconds"] is None for row in report["invocations"]], [True, False])
        self.assertEqual(self.command(write, "resume", writing_id), summary)
        self.assertEqual(len(prompts) - asked, 1)


if __name__ == "__main__":
    unittest.main()
