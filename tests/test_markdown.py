"""Tests for the Markdown report format."""
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path

from http_release_gate.cli import main


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        if self.path == "/down":
            code, body = 503, b'{"ok":false}'
        else:
            code, body = 200, b'{"ok":true}'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class MarkdownOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_port
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join()
        cls.server.server_close()

    def invoke(self, *args):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            try:
                status = main(list(args))
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue()

    def test_single_check_markdown_table(self):
        code, out = self.invoke(
            "--port", str(self.port), "--route", "/ok", "--samples", "2", "--format", "markdown"
        )
        self.assertEqual(code, 0, out)
        lines = out.splitlines()
        self.assertEqual(lines[0], "| Decision | Readiness | Success | p95 | Explanation |")
        self.assertEqual(lines[1], "| --- | --- | --- | --- | --- |")
        self.assertEqual(len(lines), 3)
        self.assertIn("| PASS | skipped | 100% |", lines[2])
        self.assertIn("The candidate met all configured limits.", lines[2])
        self.assertNotIn("/ok", out)

    def test_failed_check_markdown_row(self):
        code, out = self.invoke(
            "--port", str(self.port), "--route", "/down", "--samples", "2", "--format", "markdown"
        )
        self.assertEqual(code, 1, out)
        self.assertIn("| BLOCK | skipped | 0% |", out)
        self.assertIn("below the required 95%", out)

    def test_suite_markdown_table_escapes_names_and_hides_routes(self):
        with tempfile.TemporaryDirectory() as folder:
            policy = Path(folder) / "gate.yml"
            policy.write_text(
                f"port: {self.port}\n"
                "endpoints:\n"
                "  - name: 'Products | API'\n"
                "    route: /ok\n"
                "    samples: 2\n"
                "    min-pct: 95\n"
                "  - name: Checkout\n"
                "    route: /down\n"
                "    samples: 2\n"
                "    min-pct: 95\n"
                "    max-p95-ms: 1000\n",
                encoding="utf-8",
            )
            code, out = self.invoke("--config", str(policy), "--format", "markdown")
        self.assertEqual(code, 1, out)
        lines = out.splitlines()
        self.assertEqual(lines[0], "**Overall decision: BLOCK**")
        self.assertEqual(lines[1], "")
        self.assertEqual(lines[2], "| Endpoint | Decision | Readiness | Success | p95 | Explanation |")
        self.assertIn("| Products \\| API | PASS | skipped | 100% |", lines[4])
        self.assertIn("| Checkout | BLOCK | skipped | 0% |", lines[5])
        self.assertNotIn("/ok", out)
        self.assertNotIn("/down", out)


if __name__ == "__main__":
    unittest.main()
