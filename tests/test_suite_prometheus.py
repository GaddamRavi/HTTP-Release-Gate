"""One Prometheus snapshot for every endpoint of a YAML suite."""
import re
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path

from http_release_gate.cli import main, prometheus_suite

HEADER = re.compile(r"# (HELP|TYPE) (release_check_[a-z0-9_]+) (.+)")
SAMPLE = re.compile(r'(release_check_[a-z0-9_]+)(?:\{endpoint="([1-9][0-9]?)"\})? ([0-9.e+-]+)')
PER_ENDPOINT = {"endpoint_passed", "endpoint_success_ratio", "endpoint_p95_seconds"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen += 1
        odd = self.server.seen % 2
        self.send_response(503 if self.path.startswith("/private-flaky") and odd else 200)
        self.end_headers()
        self.wfile.write(b'{"state": "private-stale"}')

    def log_message(self, *args):
        pass


class SuitePrometheusTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "gate.yml"
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.server.seen = 0
        worker = threading.Thread(target=self.server.serve_forever, args=(0.05,))
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def snapshot(self, status, *endpoints, args=()):
        """Run the suite and return {family: {endpoint or None: value}}, read strictly."""
        rows = "".join(f"  - {row}\n" for row in endpoints)
        self.config.write_text(f"port: {self.server.server_port}\nendpoints:\n{rows}")
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main(["--config", str(self.config), "--format", "prometheus", *args])
        self.assertEqual(code, status, errors.getvalue())
        self.assertNotIn("private", output.getvalue())
        families, headers = {}, []
        for line in output.getvalue().splitlines():
            if header := HEADER.fullmatch(line):
                headers.append(header.group(1, 2))
                families.setdefault(header[2].removeprefix("release_check_"), {})
                continue
            sample = SAMPLE.fullmatch(line)
            self.assertIsNotNone(sample, line)
            name, label = sample[1].removeprefix("release_check_"), sample[2] and int(sample[2])
            self.assertEqual(headers[-1], ("TYPE", sample[1]), "samples must follow their own metadata")
            self.assertNotIn(label, families[name], "duplicate series")
            families[name][label] = float(sample[3])
        self.assertEqual(len(headers), len(set(headers)), "repeated metadata")
        self.assertEqual(set(families), PER_ENDPOINT | {"passed", "timestamp_seconds"})
        for name, samples in families.items():
            expected = list(range(1, len(endpoints) + 1)) if name in PER_ENDPOINT else [None]
            self.assertEqual(list(samples), expected)
        return families

    def test_a_passing_suite(self):
        found = self.snapshot(0, "{route: /private-a, samples: 2}", "{route: '/private-b?private=1', samples: 1}")
        self.assertEqual(found["passed"], {None: 1})
        self.assertEqual(found["endpoint_passed"], {1: 1, 2: 1})
        self.assertEqual(found["endpoint_success_ratio"], {1: 1, 2: 1})
        for seconds in found["endpoint_p95_seconds"].values():
            self.assertTrue(0 < seconds < 30, seconds)

    def test_a_mixed_suite_shows_which_entry_blocks(self):
        rows = ("{route: /private-a, samples: 2, name: private-name}",
                "{route: /private-flaky, samples: 4}",
                "{route: /private-flaky, samples: 4, min-pct: 50}",
                "{route: /private-a, samples: 1, require-key: state, expect-json: '\"private-ready\"'}")
        for status, args in ((1, ()), (0, ("--report-only",))):
            with self.subTest(args=args):
                self.server.seen = 0
                found = self.snapshot(status, *rows, args=args)
                self.assertEqual(found["passed"], {None: 0})
                self.assertEqual(found["endpoint_passed"], {1: 1, 2: 0, 3: 1, 4: 0})
                self.assertEqual(found["endpoint_success_ratio"], {1: 1, 2: 0.5, 3: 0.5, 4: 0})

    def test_the_largest_suite_has_twenty_positions(self):
        found = self.snapshot(0, *["{route: /private-a, samples: 1}"] * 20)
        self.assertEqual(len(found["endpoint_passed"]), 20)

    def test_p95_is_in_seconds(self):
        row = {"decision": "pass", "outcomes": {"ok": 1}, "samples": 1, "p95_ms": 250.0}
        text = prometheus_suite({"decision": "pass", "endpoints": [row]})
        self.assertIn('\nrelease_check_endpoint_p95_seconds{endpoint="1"} 0.25\n', text)


if __name__ == "__main__":
    unittest.main()
