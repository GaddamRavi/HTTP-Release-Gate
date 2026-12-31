"""Deterministic checks for the development benchmark. No real timing thresholds."""

import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from tools import benchmark


class OfflineBenchmarkTests(unittest.TestCase):
    def test_warmups_are_verified_but_excluded_from_both_statistics(self):
        durations = [900, 800, *range(20, 0, -1)]
        values = iter(durations)
        ticks = iter(tick for ms in durations for tick in (0, ms * 1_000_000))
        seen = []
        result = benchmark.measure(lambda: next(values), seen.append, 20, lambda: next(ticks))
        self.assertEqual(seen, durations)
        self.assertEqual(result, {"median_ms": 10.5, "p95_ms": 19})

    def test_wrong_output_or_exit_aborts_even_on_the_first_warmup(self):
        for status, output in [(2, b"ok"), (0, b"unexpected")]:
            with self.subTest(status=status), patch("tools.benchmark.subprocess.run") as run:
                run.return_value = subprocess.CompletedProcess([], status, stdout=output)
                with self.assertRaisesRegex(ValueError, "Unexpected CLI result"):
                    benchmark.cli(["--version"], 0, lambda text: text == "ok", 1)
                run.assert_called_once()

    def test_review_flag_alone_is_insufficient(self):
        base = benchmark.review.k6({"thresholds": {"http_req_duration": ["p(95)<=200"]}}, 20)
        head = benchmark.review.k6({"thresholds": {"http_req_duration": ["p(95)<=250"]}}, 20)
        result = benchmark.review.review(base, head)
        self.assertTrue(benchmark.check_review(result, 20, True))
        result["examples"]["NEWLY_ACCEPTED"]["proposed"]["decision"] = "BLOCK"
        with self.assertRaisesRegex(ValueError, "Incorrect p95"):
            benchmark.check_review(result, 20, True)

    def test_offline_smoke_report_contains_only_aggregate_measurements(self):
        revision = "a" * 40
        result = subprocess.run(
            [sys.executable, "-m", "tools.benchmark", "--revision", revision, "--trials", "1"],
            cwd=benchmark.ROOT, check=True, capture_output=True, text=True, timeout=60,
        )
        report = json.loads(result.stdout)
        self.assertEqual(report["revision"], revision)
        self.assertEqual(report["trials"], 1)
        self.assertEqual(report["warmups"], 2)
        self.assertNotIn(str(benchmark.ROOT), result.stdout)
        reviews = {f"review_k6_{n}_p95_200_to_{p}" for n in (20, 1000, 10000) for p in (200, 250)}
        self.assertEqual(set(report["review_cpu"]), reviews)
        self.assertEqual(set(report["cli_wall"]), reviews | {"version", "validate_1", "validate_20"})
        for group in ("cli_wall", "review_cpu"):
            for metrics in report[group].values():
                self.assertEqual(set(metrics), {"median_ms", "p95_ms"})
                self.assertEqual(metrics["median_ms"], metrics["p95_ms"])
