"""Check the selection order independently of the model and database."""

import random
import unittest
from collections import Counter
from copy import deepcopy

from daily_news.curation.selection import DEFAULT_POLICY, rank, validate


def event(number, **fields):
    return {
        "number": number, "rank": number, "event_id": f"event-{number:04d}", "importance": 7,
        "protected": False, "beat": "ai", "publisher": f"publisher-{number}", "platform": None,
        "medium": "feed", **fields,
    }


class RankingTests(unittest.TestCase):
    def test_skewed_input_keeps_all_reserves_and_the_same_order(self):
        rows = [event(n, publisher="forum", platform="reddit", medium="social") for n in range(80)]
        rows += [event(100 + n, beat="markets", importance=6) for n in range(50)]
        rows += [event(900, protected=True, importance=9), event(901, protected=True, importance=4)]
        original = deepcopy(rows)
        result = rank(rows, DEFAULT_POLICY)
        self.assertEqual(rows, original)
        random.Random(98).shuffle(rows)
        self.assertEqual(rank(rows, DEFAULT_POLICY), result)
        self.assertEqual([r["number"] for r in result[:2]], [900, 901])
        self.assertEqual(len(result), len(rows))
        for end in (20, 50):
            self.assertLessEqual(sum(r["publisher"] == "forum" for r in result[:end]), int(0.15 * end))
        self.assertIn("publisher_share", result[-1]["exceptions"])

    def test_social_limit_is_shared_across_publishers(self):
        rows = [event(n, platform="reddit", medium="social", beat="ai") for n in range(40)]
        rows += [event(n + 40, beat="markets") for n in range(40)]
        result = rank(rows, DEFAULT_POLICY)
        for end in (20, 50):
            self.assertEqual(sum(r["platform"] == "reddit" for r in result[:end]), int(0.25 * end))

    def test_full_supply_matches_the_requested_mix(self):
        rows = [event(i * 100 + n, beat=beat) for i, beat in enumerate(DEFAULT_POLICY["beats"]) for n in range(20)]
        result = rank(rows, DEFAULT_POLICY)
        self.assertEqual(Counter(r["beat"] for r in result[:50]), DEFAULT_POLICY["beats"])
        self.assertEqual(len(set(r["beat"] for r in result[:20])), 7)

    def test_short_edition_keeps_importance_gap_and_records_exceptions(self):
        rows = [event(2, publisher="same"), event(1, publisher="same"), event(3, importance=5, beat="global")]
        result = rank(rows, DEFAULT_POLICY)
        self.assertEqual([r["number"] for r in result], [1, 2, 3])
        self.assertEqual(result[0]["reason"], "event ID")
        self.assertEqual(result[1]["exceptions"], ["publisher_share"])
        self.assertEqual(rank([], DEFAULT_POLICY), [])

    def test_medium_breaks_ties_and_secondary_sources_never_spend_budget(self):
        rows = [event(1, secondary=["publisher-3"]), event(2), event(3, medium="journalism")]
        result = rank(rows, DEFAULT_POLICY)
        self.assertEqual(result[1]["number"], 3)
        self.assertEqual(result[1]["reason"], "medium diversity")
        self.assertEqual(result[1]["exceptions"], [])

    def test_invalid_policy_or_ambiguous_attribution_is_rejected(self):
        for changes in ({"target": True}, {"version": 2}, {"beats": {}}, {"platform_share": 0},
                        {"publisher_share": float("nan")}, {"beats": dict.fromkeys(DEFAULT_POLICY["beats"], 0)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate({**DEFAULT_POLICY, **changes})
        for rows in ([event(1), event(1)], [event(2, beat="other")]):
            with self.assertRaises(ValueError):
                rank(rows, DEFAULT_POLICY)
