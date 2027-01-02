"""Private comparison and schedule safety checks."""

import contextlib
import io
import json
from unittest.mock import patch

from daily_news import morning, publish, rollout, write
from tests.operations.test_recovery import RecoveryCase, setUpModule, tearDownModule


class RolloutTests(RecoveryCase):
    def test_help_never_registers_a_schedule(self):
        with patch.object(morning.publish_morning, "to_deployment") as register, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as stopped:
                morning.main(["--help"])
            self.assertEqual(stopped.exception.code, 0)
            register.assert_not_called()

    def test_private_export_and_repeat_window(self):
        grouping = self.group_two_reports()
        baseline = self.command(write, "run", grouping)["writing_id"]
        trial = self.command(write, "run", grouping, "--balanced")["writing_id"]
        self.command(publish, "export", trial)
        schema = self.operator.schema
        args = ["--baseline", schema, baseline] * 2 + ["--shadow", schema, trial, str(publish.RELEASE_FOLDER)]
        with contextlib.chdir(self.operator.folder), contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(rollout.main(args), 2)
        report = json.loads(output.getvalue())
        self.assertEqual(report["windows"], 1)
        self.assertEqual(report["missing"], ["seven distinct cutoffs"])
        self.assertEqual(report["shadow"]["approved"], 2)
        self.assertEqual(self.gmail.taken, [])
        self.assertFalse(self.rows("SELECT * FROM releases WHERE verified_at IS NOT NULL"))

        record = self.operator.folder / publish.deployment_record(trial)
        record.parent.mkdir(exist_ok=True)
        record.write_text("{}")
        args[-1] = str(self.operator.folder / publish.RELEASE_FOLDER)
        with contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(rollout.main(args), 2)
        self.assertIn("recorded deployment", errors.getvalue())

    def test_interrupted_time_and_gaps_survive_successful_resume(self):
        gap = {"status": "ok", "coverage": "gap", "coverage_reason": "missing_overlap"}
        report = {
            "sources": {"feed": {"collection": gap}}, "withheld": 0,
            "stages": [
                {"starts": [{"started_at": "2026-01-01T00:00:00Z"}], "stage": "collection"},
                {"starts": [{"elapsed_seconds": None}, {"elapsed_seconds": 3}],
                 "committed_at": "2026-01-01T02:00:00Z", "stage": "writing"},
            ],
        }
        with patch.object(rollout.coverage, "report", return_value=report):
            observed = rollout.observed(None, "edition")
        self.assertIsNone(observed["writing_seconds"])
        self.assertEqual(observed["collection_to_writing_seconds"], 7200)
        self.assertEqual(observed["source_gaps"], {"feed": gap})

    def test_seven_windows_also_require_matching_shadow_and_no_protected_losses(self):
        rows = [dict(window={"end": str(i)}, grouping_id=str(i), displaced=[]) for i in range(7)]
        trial = {"grouping_id": "6"}
        self.assertEqual(rollout.assess(rows, None)["status"], "incomplete")
        self.assertEqual(rollout.assess(rows, {"grouping_id": "8"})["status"], "incomplete")
        self.assertEqual(rollout.assess(rows, trial)["status"], "ready_for_review")
        rows[-1]["displaced"].append({"protected": True})
        self.assertEqual(rollout.assess(rows, trial)["status"], "incomplete")
