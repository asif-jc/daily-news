"""Cover single-source charging, including pre-metadata editions."""

import json
import unittest
from unittest.mock import Mock, patch

from daily_news.curation import attribution


class AttributionTests(unittest.TestCase):
    def test_copies_secondary_reports_and_rejected_events_do_not_consume_slots(self):
        connection = Mock()
        connection.execute.return_value = [{"number": 1, "topic": "nz-government-formation"}]
        registry = [
            dict(id="rnz-local", route="rss"), dict(id="community", route="reddit", beats=["data"]),
            dict(id="author", route="x", publisher_family="wire"),
        ]
        reports = [dict(number=n, topics=["AI"], geography=["Global"]) for n in (1, 2, 3)]
        members = [
            dict(number=1, source_id="author", copy_of=None, novelty="repeat"),
            dict(number=2, source_id="rnz-local", copy_of=None, novelty="update"),
            dict(number=3, source_id="community", copy_of=2, novelty="update"),
        ]
        event = dict(number=1, outcome="selected", event_id="a", rank=1, importance=7, members=members)
        major = dict(event, number=2, event_id="b", rank=2, importance=9, members=members[:1])
        grouping = dict(batch_id="b", analysis_id="a", grouping_id="g", profile={"watchlist": [{}]},
                        events=[event, major, dict(outcome="repeat")])
        with patch.object(attribution.batches, "read_batch", return_value={"config": {"sources": registry}}), \
             patch.object(attribution.records, "read_records", return_value={"records": reports}):
            first = attribution.candidates(connection, grouping)
            members.reverse()
            self.assertEqual(first, attribution.candidates(connection, grouping))
        self.assertEqual(json.loads(json.dumps(first)), first)
        local, wire = first
        self.assertEqual((local["publisher"], local["beat"], local["platform"]), ("rnz", "nz", None))
        self.assertEqual((wire["publisher"], wire["beat"], wire["platform"]), ("wire", "ai", "x"))
        self.assertTrue(local["protected"] and wire["protected"])

    def test_specialist_beat_and_nz_geography(self):
        record = dict(topics=["AI"], geography=["Global"])
        self.assertEqual(attribution.primary_beat({"beats": ["data"]}, record, None), "software")
        record["geography"] = ["New Zealand"]
        self.assertEqual(attribution.primary_beat({"beats": ["data"]}, record, None), "nz")
