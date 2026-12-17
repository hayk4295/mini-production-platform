import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class PlatformLabTest(unittest.TestCase):
    def run_cli(self, path):
        return subprocess.run(
            [sys.executable, "-B", str(HERE / "platform_lab.py"), str(path)],
            cwd=HERE, capture_output=True, text=True, timeout=8,
        )

    def case(self, *modes, open_after=2, recover_after=2):
        phases = [{"mode": mode, "ticks": 1} for mode in modes]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_text(json.dumps({
                "open_after": open_after, "recover_after": recover_after, "phases": phases,
            }))
            result = self.run_cli(path)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result.returncode, json.loads(result.stdout)

    def invalid(self, scenario):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scenario.json"
            path.write_bytes(scenario)
            result = self.run_cli(path)
        self.assertEqual(result.returncode, 2, (result.stdout, result.stderr))
        self.assertEqual(result.stdout, "")
        self.assertIn("drill error:", result.stderr)

    def test_full_shift_has_two_distinct_incident_lifecycles(self):
        result = self.run_cli(HERE / "shift.example.json")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(
            [(e["tick"], e["event"], e["id"]) for e in report["events"]],
            [(4, "opened", 1), (8, "resolved", 1), (10, "opened", 2), (12, "resolved", 2)],
        )
        self.assertEqual([e["signal"] for e in report["events"] if e["event"] == "opened"],
                         ["order_failed", "not_ready"])
        self.assertEqual((report["sampled_ticks"], report["total_ticks"]), (11, 12))
        self.assertIsNone(report["open_incident_id"])

    def test_healthy_order_and_health_use_real_http_success(self):
        code, report = self.case("healthy")
        self.assertEqual(code, 0)
        snap = report["observations"][0]
        self.assertEqual((snap["live_status"], snap["ready_status"], snap["order_status"]),
                         (200, 200, 200))
        self.assertIs(snap["valid_receipt"], True)
        self.assertEqual(report["events"], [])

    def test_health_success_does_not_mean_order_contract_succeeds(self):
        code, report = self.case("broken_order", open_after=1)
        self.assertEqual(code, 1)
        snap = report["observations"][0]
        self.assertEqual((snap["live_status"], snap["ready_status"], snap["order_status"]),
                         (200, 200, 200))
        self.assertIs(snap["valid_receipt"], False)
        self.assertEqual(report["events"][0]["signal"], "order_failed")

    def test_unready_service_is_still_live(self):
        code, report = self.case("unready", open_after=1)
        self.assertEqual(code, 1)
        snap = report["observations"][0]
        self.assertEqual((snap["live_status"], snap["ready_status"], snap["order_status"]),
                         (200, 503, 503))
        self.assertEqual(snap["outcome"], "not_ready")

    def test_missing_sample_does_not_prove_failure_or_open_incident(self):
        code, report = self.case("no_sample", "no_sample", open_after=1)
        self.assertEqual(code, 1)
        self.assertEqual(report["events"], [])
        self.assertEqual(report["final_outcome"], "unknown")
        self.assertEqual(report["sampled_ticks"], 0)
        self.assertIsNone(report["observations"][0]["live_status"])

    def test_missing_sample_breaks_failure_streak(self):
        code, report = self.case("unready", "no_sample", "unready", "healthy")
        self.assertEqual(code, 0)
        self.assertEqual(report["events"], [])

    def test_missing_sample_does_not_close_incident_or_bridge_recovery(self):
        code, report = self.case("unready", "healthy", "no_sample", "healthy", open_after=1)
        self.assertEqual(code, 1)
        self.assertEqual(report["final_outcome"], "healthy")
        self.assertEqual(report["open_incident_id"], 1)
        self.assertEqual([e["event"] for e in report["events"]], ["opened"])

    def test_one_open_event_for_continued_impact_across_signals(self):
        code, report = self.case("unready", "broken_order", "unready", open_after=1)
        self.assertEqual(code, 1)
        self.assertEqual(len(report["events"]), 1)

    def test_strict_json_rejects_duplicate_keys(self):
        self.invalid(b'{"open_after":1,"open_after":2,"recover_after":1,"phases":[]}')

    def test_rejects_external_target_parameter(self):
        self.invalid(b'{"open_after":1,"recover_after":1,"phases":[],"url":"https://example.com"}')

    def test_rejects_bools_as_tick_counts_and_thresholds(self):
        self.invalid(b'{"open_after":true,"recover_after":1,"phases":[{"mode":"healthy","ticks":1}]}')
        self.invalid(b'{"open_after":1,"recover_after":1,"phases":[{"mode":"healthy","ticks":true}]}')

    def test_rejects_oversized_scenarios_and_tick_totals(self):
        self.invalid(b" " * 16_385)
        self.invalid(b'{"open_after":1,"recover_after":1,"phases":[{"mode":"healthy","ticks":121}]}')

    def test_missing_file_has_no_partial_report(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_cli(Path(directory) / "missing.json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("drill error:", result.stderr)


if __name__ == "__main__":
    unittest.main()
