"""Exercise selection through real writing checkpoints and saved outcomes."""

import json
from unittest.mock import patch

from daily_news.curation import selection
from daily_news import write
from tests.operations.test_recovery import RecoveryCase, setUpModule, tearDownModule


class EditorialTests(RecoveryCase):
    def setUp(self):
        super().setUp()
        self.policy = self.operator.folder / "policy.json"
        self.policy.write_text(json.dumps({**selection.DEFAULT_POLICY, "target": 1}))

    def report(self, *args):
        summary = self.command(write, *args)
        return json.loads((self.operator.folder / summary["report"]).read_text())

    def test_replay_uses_only_reviewed_events_and_matches_live_selection(self):
        grouping = self.group_two_reports()
        baseline = self.report("run", grouping)
        self.assertNotIn("selection", baseline["config"])
        replay = self.command(write, "replay", baseline["writing_id"], "--policy", "policy.json")
        self.assertEqual(replay["baseline"]["approved"], 2)
        self.assertGreater(replay["estimated_calls_avoided"], 0)
        live = self.report("run", grouping, "--policy", "policy.json")
        self.assertEqual([row["event_id"] for row in live["stories"]], replay["candidate"]["event_ids"])
        self.assertEqual(live["totals"]["reserved"], 1)
        self.command(write, "replay", live["writing_id"], exit_code=2)
        self.assertIn("recorded decision", self.errors.getvalue())

    def test_withheld_slot_is_refilled_once_on_resume(self):
        grouping = self.group_two_reports()
        withheld = dict(outcome="withheld", reason="unsupported", content=None, omitted={},
                        revisions=0, reference_evidence_id=None)
        with patch.object(write, "write_story", side_effect=[withheld, SystemExit()]), self.assertRaises(SystemExit):
            self.command(write, "run", grouping, "--policy", "policy.json")
        writing_id = self.started_id()
        self.policy.write_text("{}")
        with patch.object(write, "write_story", wraps=write.write_story) as writer:
            report = self.report("resume", writing_id)
            self.command(write, "resume", writing_id)
            self.assertEqual(writer.call_count, 1)
        self.assertEqual(report["config"]["selection"]["policy"]["target"], 1)
        self.assertEqual(report["totals"]["outcomes"], {"approved": 1, "withheld": 1})
        self.assertEqual(report["totals"]["reserved"], 0)
