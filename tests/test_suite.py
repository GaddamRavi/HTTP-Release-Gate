"""Exercise suite validation, typed assertions, timeouts and CI evidence."""
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

from http_release_gate.cli import main
from http_release_gate.lab import LabService, serve


class SuiteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / "gate.yml"
        self.xml = Path(temp.name) / "gate.xml"

    def invoke(self, *args):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            try:
                status = main(list(args))
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue()

    def test_all_endpoints_run_and_any_failure_blocks(self):
        with serve(LabService()) as url:
            self.config.write_text(f"""port: {url.rsplit(':', 1)[1]}
timeout-ms: 1500
endpoints:
  - route: /work
    samples: 1
    require-key: status
    expect-json: '"private-fixture"'
  - route: /work
    samples: 3
    require-key: status
""")
            code, output = self.invoke("--config", str(self.config), "--junit", str(self.xml))
        self.assertEqual(code, 1, output)
        data = json.loads(output)
        self.assertEqual(data["decision"], "block")
        self.assertEqual(data["endpoints"][0]["outcomes"], {"value_mismatch": 1})
        self.assertEqual(data["endpoints"][1]["outcomes"], {"ok": 3})
        root = ET.parse(self.xml).getroot()
        self.assertEqual(root.get("tests"), "2")
        self.assertEqual(len(root.findall("testcase/failure")), 1)
        for secret in ["private-fixture", "/work"]:
            self.assertNotIn(secret, self.xml.read_text() + output)

    def test_all_invalid_policies_fail_before_traffic(self):
        base = "port: 8001\nendpoints:\n  - route: /ok\n"
        for suffix in ["  - route: //other", "    timeout-ms: 0", "    min-pct: false",
                       "    samples: 0", "    samples: 2\n    samples: 5",
                       "    expect-json: '1'", "    unknown: secret-string", "  - &ref {route: /x}",
                       "  - !!python/object:fake {}", "port: 9000", "  - route: /x\n    samples: 2.0"]:
            self.config.write_text(base + suffix)
            with self.subTest(suffix=suffix), patch("http_release_gate.cli.probe") as probe:
                code, output = self.invoke("--config", str(self.config))
                self.assertEqual(code, 2)
                self.assertNotIn("secret-string", output)
                probe.assert_not_called()

    def test_configuration_does_not_ignore_single_route_options(self):
        self.config.write_text("port: 8001\nendpoints: [{route: /work}]")
        with patch("http_release_gate.cli.probe") as probe:
            for opts in [("--min-pct", "99"), ("--auth-env", "TOKEN"), ("--method", "POST"),
                         ("--route", "/other"), ("--format", "prometheus")]:
                self.assertEqual(self.invoke("--config", str(self.config), *opts)[0], 2)
            probe.assert_not_called()

    @patch("http_release_gate.cli.HTTPConnection")
    def test_exact_type_and_timeout(self, connection):
        response = connection.return_value.getresponse.return_value
        response.status, response.length, response.read.return_value = 200, 0, b'{"flag":true}'
        for expected, status in [("true", 0), ("1", 1), ('"true"', 1), ("null", 1)]:
            result, output = self.invoke("--port", "8001", "--timeout-ms", "125",
                                         "--samples", "1", "--require-key", "flag", "--expect-json", expected)
            self.assertEqual(result, status, output)
        self.assertTrue(all(c.kwargs["timeout"] == 0.125 for c in connection.call_args_list))
        self.assertEqual(connection.call_count, 8)

    def test_unsafe_timeout_or_expectation(self):
        with patch("http_release_gate.cli.probe") as probe:
            for opts in [("--timeout-ms", "0"), ("--timeout-ms", "60001"), ("--expect-json", "null"),
                         ("--require-key", "x", "--expect-json", "NaN"),
                         ("--require-key", "x", "--expect-json", "[]")]:
                self.assertEqual(self.invoke("--port", "8001", *opts)[0], 2)
            probe.assert_not_called()

    def test_junit_preserves_previous_result(self):
        args = ["--junit", str(self.xml), "--samples", "1"]
        self.assertEqual(self.invoke("--demo", "healthy", *args)[0], 0)
        original = self.xml.read_bytes()
        self.assertEqual(ET.fromstring(original).get("failures"), "0")
        self.assertEqual(self.invoke("--demo", "login", *args)[0], 2)
        self.assertEqual(self.xml.read_bytes(), original)

    def test_suite_error_budget_boundaries_and_summary(self):
        # 1 failure in 100 at 1% passes; 1 failure in 20 at 1% blocks the whole suite even when later checks pass.
        self.config.write_text("""port: 8001
endpoints:
  - name: checkout-ok
    route: /checkout
    samples: 100
    max-error-pct: 1
  - name: health-fail
    route: /health
    samples: 20
    max-error-pct: 1
  - name: later-ok
    route: /later
    samples: 5
    min-pct: 100
""")
        outcomes = ["http_503"] + ["ok"] * 99 + ["http_503"] + ["ok"] * 19 + ["ok"] * 5
        with patch("http_release_gate.cli.probe", side_effect=outcomes):
            code, output = self.invoke("--config", str(self.config), "--format", "json")
        self.assertEqual(code, 1, output)
        data = json.loads(output)
        self.assertEqual(data["decision"], "block")
        self.assertEqual([r["decision"] for r in data["endpoints"]], ["pass", "block", "pass"])
        self.assertEqual(data["endpoints"][0]["max_error_pct"], 1.0)
        self.assertEqual(data["endpoints"][0]["minimum_pct"], 99.0)
        self.assertIn("observed 5%", data["endpoints"][1]["explanation"])
        self.assertIn("1/20 requests", data["endpoints"][1]["explanation"])

        # Fractional error budgets parsed without float rounding (0.25% float and '0.50' string).
        self.config.write_text("""port: 8001
endpoints:
  - name: strict-zero
    route: /a
    samples: 2
    max-error-pct: 0
  - name: quarter-pct
    route: /b
    samples: 4
    max-error-pct: 0.25
  - name: half-pct
    route: /c
    samples: 4
    max-error-pct: '0.50'
""")
        with patch("http_release_gate.cli.probe", return_value="ok"):
            code, output = self.invoke("--config", str(self.config), "--format", "json")
        self.assertEqual(code, 0, output)
        eps = json.loads(output)["endpoints"]
        self.assertEqual([e["max_error_pct"] for e in eps], [0.0, 0.25, 0.5])

    def test_suite_p99_equality_and_small_sample(self):
        # Exact equality (500 ms == 500 ms) passes; 500.000001 ms blocks with measured value in markdown summary.
        self.config.write_text("""port: 8001
endpoints:
  - name: fast-boundary
    route: /fast
    samples: 5
    max-p99-ms: 500
  - name: tail-slow
    route: /slow
    samples: 5
    max-p99-ms: 500
  - name: legacy-check
    route: /legacy
    samples: 2
    min-pct: 100
""")
        # 5 samples -> nearest-rank p99 picks index (99*5 - 1)//100 = 4 (the slowest attempt).
        ns = [100_000_000, 100_000_000, 100_000_000, 100_000_000, 500_000_000]
        ns_slow = [100_000_000, 100_000_000, 100_000_000, 100_000_000, 500_000_001]
        ns_legacy = [50_000_000, 60_000_000]
        ticks = []
        for dur in ns + ns_slow + ns_legacy:
            ticks.extend([0, dur])
        with patch("http_release_gate.cli.probe", return_value="ok"), patch(
                "http_release_gate.cli.time.perf_counter_ns", side_effect=ticks):
            code, output = self.invoke("--config", str(self.config), "--format", "markdown")
        self.assertEqual(code, 1, output)
        self.assertIn("**Overall decision: BLOCK**", output)
        self.assertIn("tail-slow", output)
        self.assertIn("p99 was 500.000001 ms, above 500 ms.", output)
        # Re-run in JSON to confirm fast-boundary passed with p99 == 500 and legacy check has no p99 field.
        with patch("http_release_gate.cli.probe", return_value="ok"), patch(
                "http_release_gate.cli.time.perf_counter_ns", side_effect=ticks):
            code, output = self.invoke("--config", str(self.config), "--format", "json")
        self.assertEqual(code, 1, output)
        eps = json.loads(output)["endpoints"]
        self.assertEqual([e["decision"] for e in eps], ["pass", "block", "pass"])
        self.assertEqual(eps[0]["p99_ms"], 500.0)
        self.assertNotIn("p99_ms", eps[2])

    def test_suite_invalid_p99_and_error_budget_fail_before_traffic(self):
        base = "port: 8001\nendpoints:\n  - route: /ok\n"
        invalid = [
            "    min-pct: 95\n    max-error-pct: 1",
            "    max-p99-ms: 0",
            "    max-p99-ms: 3600001",
            "    max-p99-ms: false",
            "    max-p99-ms: '10'",
            "    max-p99-ms: 10.5",
            "    max-error-pct: -1",
            "    max-error-pct: 100",
            "    max-error-pct: 1.234",
            "    max-error-pct: true",
            "    max-error-pct: false",
            "    max-error-pct: null",
            "    max-error-pct: .inf",
            "    max-error-pct: .nan",
            "    max-error-pct: '1e-2'",
        ]
        for suffix in invalid:
            self.config.write_text(base + suffix)
            with self.subTest(suffix=suffix), patch("http_release_gate.cli.probe") as probe:
                code, output = self.invoke("--config", str(self.config))
                self.assertEqual(code, 2, output)
                probe.assert_not_called()
