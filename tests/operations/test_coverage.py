"""Reconcile direct citations against saved evidence and approved stories."""

from daily_news import coverage, write
from tests.operations.test_recovery import RecoveryCase, setUpModule, tearDownModule


class CoverageTests(RecoveryCase):
    def test_saved_edition_is_repeatable(self):
        edition = self.command(write, "run", self.group_two_reports())["writing_id"]
        first = self.command(coverage, edition)
        self.assertEqual(first, self.command(coverage, edition))
        self.assertEqual(first["stories"], 2)
        self.assertEqual(sum(row["cited_stories"] for row in first["sources"].values()), 2)
        self.assertEqual(len(first["stages"]), 5)
        self.assertNotIn("headers", str(first["sources"]))

    def test_citations_and_discovery_have_different_grains(self):
        section = {"citations": [{"number": 1}, {"number": 2}, {"number": 3},
                                 {"number": None, "url": "https://example.org/article"}]}
        direct, refs = coverage.credits([{"sections": [section, section]}], {1: "a", 2: "b", 3: "a"})
        self.assertEqual(direct, {"a": 1, "b": 1})
        self.assertEqual(refs, {"example.org": 1})
        part = dict(event=1, selection="selected", writing="approved", evidence="direct", analysis="ready")
        found = coverage.source_counts([part, part])
        self.assertEqual(found["analysis"]["ready"], 2)
        self.assertEqual(found["writing"]["approved"], 1)
