"""Tests for nested JSON keys, status codes, keep-alive, readiness retries, and suite enhancements."""
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from xml.etree import ElementTree as ET

from http_release_gate.cli import check, main
from http_release_gate.request import Request

ROOT = Path(__file__).resolve().parents[1]


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.calls.append((self.path, self.headers.get("Connection", "")))
        if self.path == "/ready-flaky":
            self.server.ready_attempts += 1
            code = 503 if self.server.ready_attempts < 3 else 200
            body = b'{"ready":true}'
        elif self.path == "/nested":
            code, body = 200, b'{"data":{"products":[{"id":1}],"meta":{"version":3}}}'
        elif self.path == "/created":
            code, body = 201, b'{"created":true}'
        else:
            code, body = 200, b'{"ok":true}'
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class ImprovementTests(unittest.TestCase):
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

    def setUp(self):
        self.server.calls = []
        self.server.ready_attempts = 0

    def invoke(self, *args):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            try:
                status = main(list(args))
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue()

    def test_nested_json_key_and_expect_json(self):
        code, out = self.invoke(
            "--port", str(self.port), "--route", "/nested",
            "--samples", "2", "--require-key", "data.meta.version", "--expect-json", "3",
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["outcomes"], {"ok": 2})

        code_bad, out_bad = self.invoke(
            "--port", str(self.port), "--route", "/nested",
            "--samples", "1", "--require-key", "data.missing.key",
        )
        self.assertEqual(code_bad, 1, out_bad)
        self.assertEqual(json.loads(out_bad)["outcomes"], {"missing_key": 1})

    def test_expect_status_allows_custom_codes(self):
        code, out = self.invoke(
            "--port", str(self.port), "--route", "/created",
            "--samples", "2", "--expect-status", "200,201", "--require-key", "created",
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["outcomes"], {"ok": 2})

        code_bad, _ = self.invoke("--port", str(self.port), "--route", "/created", "--expect-status", "999")
        self.assertEqual(code_bad, 2)

    def test_ready_retries_recovers_before_sampling(self):
        report = check(
            self.port, "/ready-flaky", "/nested", 2, 100, "data.products",
            ready_retries=3, ready_retry_delay_ms=50,
        )
        self.assertEqual(report["decision"], "pass")
        self.assertEqual(report["ready"], "ok")
        self.assertEqual(self.server.ready_attempts, 3)

    def test_keep_alive_reuses_connection(self):
        report = check(
            self.port, None, "/nested", 4, 100, "data.products",
            request=Request(keep_alive=True),
        )
        self.assertEqual(report["decision"], "pass")
        self.assertEqual(len(self.server.calls), 4)
        self.assertTrue(all(conn.lower() == "keep-alive" for _, conn in self.server.calls))

    def test_suite_name_html_and_expect_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "gate.yml"
            html = Path(tmp) / "suite.html"
            xml = Path(tmp) / "suite.xml"
            cfg.write_text(f"""port: {self.port}
endpoints:
  - name: nested-products
    route: /nested
    require-key: data.meta.version
    expect-json: '3'
    samples: 2
  - name: created-endpoint
    route: /created
    expect-status: [200, 201]
    samples: 2
""", encoding="utf-8")
            code, out = self.invoke("--config", str(cfg), "--html", str(html), "--junit", str(xml))
            self.assertEqual(code, 0, out)
            payload = json.loads(out)
            self.assertEqual(payload["decision"], "pass")
            self.assertEqual(payload["endpoints"][0]["name"], "nested-products")
            page = html.read_text(encoding="utf-8")
            self.assertIn("nested-products", page)
            self.assertIn("created-endpoint", page)
            root = ET.parse(xml).getroot()
            names = [tc.get("name") for tc in root.findall("testcase")]
            self.assertEqual(names, ["nested-products", "created-endpoint"])

    def test_action_gate_handles_none_p95_in_suite_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "gate.yml"
            cfg.write_text(f"""port: {self.port}
endpoints:
  - name: created-check
    route: /created
    expect-status: 201
    samples: 1
""", encoding="utf-8")
            outputs = Path(tmp) / "outputs"
            summary = Path(tmp) / "summary"
            env = dict(
                os.environ,
                CHECK_CONFIG=str(cfg),
                GITHUB_OUTPUT=str(outputs),
                GITHUB_STEP_SUMMARY=str(summary),
            )
            result = subprocess.run(
                [sys.executable, str(ROOT / "tools/action_gate.py")],
                env=env, cwd=tmp, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("decision=pass", outputs.read_text(encoding="utf-8"))
            self.assertIn("created-check", summary.read_text(encoding="utf-8"))

    def test_friendly_connection_error_message(self):
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            unused_port = sock.getsockname()[1]
        code, out = self.invoke("--port", str(unused_port), "--samples", "1")
        self.assertEqual(code, 1, out)
        payload = json.loads(out)
        self.assertEqual(payload["ready"], "transport_error")
        self.assertIn(f"Could not connect to port {unused_port}. Is your app running?", payload["explanation"])
