"""Tests for accessible per-request timing tables in standalone HTML reports."""
import re
import unittest

from http_release_gate.report import html_report, html_suite_report


def _sample(**overrides):
    data = {
        "decision": "pass",
        "ready": "ok",
        "samples": 3,
        "outcomes": {"ok": 3},
        "failures": [],
        "durations_ms": [12.345, 250.5, 18.0],
        "success_pct": 100.0,
        "error_pct": 0.0,
        "minimum_pct": 95.0,
        "p95_ms": 95.0,
        "max_p95_ms": 100.0,
        "latency_exceeded": False,
    }
    data.update(overrides)
    return data


def _extract_rows(html: str) -> list[tuple[str, ...]]:
    return re.findall(
        r"<tr[^>]*><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td></tr>",
        html,
    )


class ReportHtmlAccessibilityTests(unittest.TestCase):
    def test_single_check_preserves_tiles_and_distinguishes_slow_request_from_gate(self):
        html = html_report(_sample())

        # Visual tiles preserved in submission order.
        self.assertIn('<li class="" title="Request 1 · ok · 12.345 ms">1</li>', html)
        self.assertIn('<li class="slow" title="Request 2 · ok · 250.500 ms">2</li>', html)
        self.assertIn('<li class="" title="Request 3 · ok · 18.000 ms">3</li>', html)

        # Native collapsible details table with column headers.
        self.assertIn('<details class="timings"><summary>Request timings (3 requests)</summary>', html)
        for header in ("Request", "Elapsed (ms)", "Outcome", "Over p95 limit?"):
            self.assertIn(f'<th scope="col">{header}</th>', html)

        self.assertEqual(
            _extract_rows(html),
            [
                ("1", "12.345", "ok", "No"),
                ("2", "250.500", "ok", "Yes"),
                ("3", "18.000", "ok", "No"),
            ],
        )
        self.assertIn("Overall p95 gate: within limit", html)
        self.assertIn("does not fail the overall p95 gate on its own", html)
        self.assertNotIn("<script", html.lower())

    def test_failed_request_exceeded_gate_and_escaping(self):
        report = _sample(
            decision="block",
            outcomes={"ok": 1, "http_503": 1},
            samples=2,
            durations_ms=[10.0, 420.125],
            failures=[{"request": 2, "outcome": "http_503<script>alert(1)</script>"}],
            success_pct=50.0,
            error_pct=50.0,
            p95_ms=420.125,
            max_p95_ms=100.0,
            latency_exceeded=True,
        )
        html = html_report(report)

        self.assertEqual(
            _extract_rows(html),
            [
                ("1", "10.000", "ok", "No"),
                ("2", "420.125", "http_503&lt;script&gt;alert(1)&lt;/script&gt;", "Yes"),
            ],
        )
        self.assertIn("Overall p95 gate: exceeded", html)
        self.assertNotIn("<script>alert(1)</script>", html)

    def test_skipped_work_and_missing_latency_limit(self):
        skipped = html_report(
            _sample(
                decision="block",
                ready="http_503",
                samples=0,
                outcomes={},
                failures=[],
                durations_ms=[],
                success_pct=None,
                error_pct=0.0,
                p95_ms=None,
                max_p95_ms=100.0,
                latency_exceeded=False,
            )
        )
        self.assertIn("<summary>Request timings (skipped)</summary>", skipped)
        self.assertIn("Work requests were skipped; no request timings were recorded.", skipped)
        self.assertNotIn("<table>", skipped)

        no_limit = html_report(
            _sample(samples=1, outcomes={"ok": 1}, durations_ms=[42.5], p95_ms=42.5, max_p95_ms=None)
        )
        self.assertEqual(_extract_rows(no_limit), [("1", "42.500", "ok", "No limit")])
        self.assertIn("Overall p95 gate: no limit configured.", no_limit)
        self.assertIn("<summary>Request timings (1 request)</summary>", no_limit)

    def test_multi_endpoint_suite_has_independent_escaped_tables(self):
        suite = {
            "decision": "block",
            "endpoints": [
                {
                    **_sample(
                        name="Orders <b>API</b>",
                        samples=2,
                        outcomes={"ok": 2},
                        durations_ms=[5.0, 15.0],
                        p95_ms=15.0,
                        max_p95_ms=50.0,
                    ),
                    "explanation": "Passed.",
                },
                {
                    **_sample(
                        name="Billing",
                        decision="block",
                        samples=2,
                        outcomes={"ok": 1, "http_503": 1},
                        failures=[{"request": 2, "outcome": "http_503"}],
                        durations_ms=[20.0, 180.0],
                        success_pct=50.0,
                        error_pct=50.0,
                        p95_ms=180.0,
                        max_p95_ms=100.0,
                        latency_exceeded=True,
                    ),
                    "explanation": "p95 exceeded.",
                },
            ],
        }
        html = html_suite_report(suite)

        self.assertEqual(html.count('<details class="timings">'), 2)
        self.assertIn("Orders &lt;b&gt;API&lt;/b&gt;", html)
        self.assertNotIn("Orders <b>API</b>", html)
        self.assertEqual(
            _extract_rows(html),
            [
                ("1", "5.000", "ok", "No"),
                ("2", "15.000", "ok", "No"),
                ("1", "20.000", "ok", "No"),
                ("2", "180.000", "http_503", "Yes"),
            ],
        )
        self.assertIn("Overall p95 gate: within limit", html)
        self.assertIn("Overall p95 gate: exceeded", html)


if __name__ == "__main__":
    unittest.main()
