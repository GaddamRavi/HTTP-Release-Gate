"""Verify the synthetic examples in docs/latency-budget.md and CLI p95."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from http_release_gate.cli import check

ROOT = Path(__file__).resolve().parents[1]
MS = 1_000_000


class LatencyBudgetExampleTests(unittest.TestCase):
    def test_documented_samples(self):
        cases = [
            ([100] * 9 + [300], 300, "block"),
            ([100] * 19 + [300], 100, "pass"),
            ([100] * 18 + [250, 300], 250, "pass"),
            ([100] * 18 + [251, 300], 251, "block"),
        ]
        for durations, p95, decision in cases:
            with self.subTest(durations=durations):
                # Reverse the input to also check that rank is independent of order.
                ticks = [tick for duration in reversed(durations) for tick in (0, duration * MS)]
                with patch("http_release_gate.cli.probe", return_value="ok"), \
                        patch("http_release_gate.cli.time.perf_counter_ns", side_effect=ticks):
                    report = check(8001, "/ready", "/work", len(durations), 95, None, 250)
                self.assertEqual(report["p95_ms"], p95)
                self.assertEqual(report["decision"], decision)
                self.assertEqual(report["latency_exceeded"], decision == "block")

    def test_cli_reports_nearest_rank_for_live_samples(self):
        for count in (10, 20):
            with self.subTest(count=count):
                result = subprocess.run(
                    [sys.executable, "release_check.py", "--demo", "healthy", "--samples", str(count),
                     "--max-p95-ms", "60000", "--format", "json"],
                    cwd=ROOT, capture_output=True, text=True, timeout=30, check=True,
                )
                report = json.loads(result.stdout)
                self.assertEqual(len(report["durations_ms"]), count)
                self.assertEqual(report["p95_ms"], sorted(report["durations_ms"])[(95 * count - 1) // 100])
                self.assertEqual(report["decision"], "pass")
