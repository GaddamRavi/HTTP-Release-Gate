"""Opt-in early stop when the success threshold is mathematically unreachable (#59)."""
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

from http_release_gate.cli import check, main, render, success_impossible
from http_release_gate.report import explain


class Flaky(BaseHTTPRequestHandler):
    """Fails the first ``server.failures`` work requests, then succeeds."""

    def do_GET(self):
        if self.path == "/work":
            self.server.seen += 1
            status = 503 if self.server.seen <= self.server.failures else 200
        else:
            status = 200
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


@contextmanager
def fixture(failures):
    with HTTPServer(("127.0.0.1", 0), Flaky) as server:
        server.seen = 0
        server.failures = failures
        worker = threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


class SuccessImpossible(unittest.TestCase):
    def test_equality_boundary_at_95_of_100(self):
        # Five failures can still reach exactly 95 successes; six cannot.
        self.assertFalse(success_impossible(100, 0, 95, 95))
        self.assertTrue(success_impossible(100, 0, 94, 95))

    def test_small_sample_rounding(self):
        # 95% of 20 needs 19 successes: one failure is recoverable, two are not.
        self.assertFalse(success_impossible(20, 18, 1, 95))
        self.assertTrue(success_impossible(20, 17, 1, 95))
        # 50% of 3 needs 2 successes (100*1 < 50*3), not 1.
        self.assertTrue(success_impossible(3, 1, 0, 50))
        self.assertFalse(success_impossible(3, 2, 0, 50))

    def test_all_pass_is_never_impossible(self):
        self.assertFalse(success_impossible(100, 100, 0, 100))


class EarlyStopCheck(unittest.TestCase):
    def test_stops_after_sixth_failure_and_blocks(self):
        with fixture(failures=100) as server:
            report = check(server.server_port, None, "/work", 100, 95, None,
                           stop_when_impossible=True)
        self.assertEqual(report["decision"], "block")
        self.assertEqual(report["requested_samples"], 100)
        self.assertEqual(report["completed_samples"], 6)
        self.assertEqual(report["skipped_samples"], 94)
        self.assertTrue(report["early_stopped"])
        self.assertTrue(report["partial"])
        self.assertEqual(report["reason"], "success_impossible")
        # Skipped samples are not failures.
        self.assertEqual(report["samples"], 6)
        self.assertEqual(report["outcomes"], {"http_503": 6})
        self.assertIn("Stopped early after 6 of 100", explain(report))
        self.assertIn("94 skipped", render(report))

    def test_five_failures_then_recovery_passes(self):
        with fixture(failures=5) as server:
            report = check(server.server_port, None, "/work", 100, 95, None,
                           stop_when_impossible=True)
        self.assertEqual(report["decision"], "pass")
        self.assertEqual(report["completed_samples"], 100)
        self.assertFalse(report["early_stopped"])

    def test_default_behaviour_is_unchanged(self):
        with fixture(failures=100) as server:
            report = check(server.server_port, None, "/work", 100, 95, None)
        self.assertEqual(report["decision"], "block")
        self.assertEqual(report["samples"], 100)
        self.assertNotIn("early_stopped", report)

    def test_parallel_drains_in_flight_and_skips_the_rest(self):
        with fixture(failures=100) as server:
            report = check(server.server_port, None, "/work", 100, 95, None,
                           concurrency=4, stop_when_impossible=True)
        self.assertEqual(report["decision"], "block")
        self.assertTrue(report["early_stopped"])
        # At most the in-flight window past the sixth failure is drained.
        self.assertGreaterEqual(report["completed_samples"], 6)
        self.assertLessEqual(report["completed_samples"], 9)
        self.assertEqual(report["completed_samples"] + report["skipped_samples"], 100)
        self.assertEqual(sum(report["outcomes"].values()), report["completed_samples"])

    def test_flag_rejects_latency_and_error_budgets(self):
        for extra in (["--max-p95-ms", "100"], ["--max-p99-ms", "100"],
                      ["--max-error-pct", "5"], ["--baseline-port", "9"]):
            with self.assertRaises(SystemExit) as caught:
                main(["--port", "9", "--route", "/work",
                      "--stop-when-impossible", *extra])
            self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
