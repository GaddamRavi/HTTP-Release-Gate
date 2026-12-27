"""Tests for response shape recording and drift detection (--save-shape / --check-shape)."""
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest

from http_release_gate.cli import main


class _ShapeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        payloads = {
            "/v1": {"items": [{"price": 19.99, "stock": 5, "secret": "do-not-save"}], "total": 1},
            "/v1-extra": {"items": [{"price": 12, "stock": 3, "secret": "still-here", "currency": "USD"}], "total": 1, "page": 1},
            "/v2-drift": {"items": [{"price": "19.99", "secret": "still-here"}], "total": 1},
            "/v1-empty": {"items": [], "total": 0},
        }
        data = payloads.get(self.path, {"ok": True})
        body = json.dumps(data).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class ShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _ShapeHandler)
        cls.port = cls.server.server_port
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join()
        cls.server.server_close()

    def invoke(self, *args):
        stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main(list(args))
            except SystemExit as exc:
                code = exc.code
        return code, stdout.getvalue(), stderr.getvalue()

    def test_save_shape_stores_types_only_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            shape_file = Path(tmp) / "shape.json"
            code, out, err = self.invoke(
                "--port", str(self.port), "--route", "/v1", "--samples", "1",
                "--save-shape", str(shape_file),
            )
            self.assertEqual(code, 0, out + err)
            self.assertIn("Review field names before committing", err)
            raw = shape_file.read_text(encoding="utf-8")
            self.assertNotIn("do-not-save", raw)
            self.assertNotIn("19.99", raw)
            saved = json.loads(raw)
            self.assertEqual(saved["fields"]["items"]["items"]["fields"]["price"], {"type": "number"})

            # Refuses to overwrite existing file
            code2, _, _ = self.invoke(
                "--port", str(self.port), "--route", "/v1", "--samples", "1",
                "--save-shape", str(shape_file),
            )
            self.assertEqual(code2, 2)

    def test_check_shape_allows_new_fields_and_blocks_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            shape_file = Path(tmp) / "shape.json"
            self.assertEqual(
                self.invoke("--port", str(self.port), "--route", "/v1", "--samples", "1",
                            "--save-shape", str(shape_file))[0],
                0,
            )

            # New fields allowed
            code_ok, out_ok, _ = self.invoke(
                "--port", str(self.port), "--route", "/v1-extra", "--samples", "1",
                "--check-shape", str(shape_file),
            )
            self.assertEqual(code_ok, 0, out_ok)

            # Empty array allowed
            code_empty, out_empty, _ = self.invoke(
                "--port", str(self.port), "--route", "/v1-empty", "--samples", "1",
                "--check-shape", str(shape_file),
            )
            self.assertEqual(code_empty, 0, out_empty)

            # Removed field + changed type blocked with clear drift lines
            code_drift, out_drift, _ = self.invoke(
                "--port", str(self.port), "--route", "/v2-drift", "--samples", "1",
                "--check-shape", str(shape_file),
            )
            self.assertEqual(code_drift, 1, out_drift)
            report = json.loads(out_drift)
            self.assertEqual(report["outcomes"], {"shape_drift": 1})
            self.assertIn("items[].price  was number, now string", report["drift"])
            self.assertIn("items[].stock  missing", report["drift"])
            self.assertIn("items[].price  was number, now string", report["explanation"])

            # Ignoring both drifting fields allows the check to pass
            code_ignored, out_ignored, _ = self.invoke(
                "--port", str(self.port), "--route", "/v2-drift", "--samples", "1",
                "--check-shape", str(shape_file),
                "--ignore-field", "items[].price",
                "--ignore-field", "items[].stock",
            )
            self.assertEqual(code_ignored, 0, out_ignored)

    def test_invalid_shape_flag_combinations(self):
        with tempfile.TemporaryDirectory() as tmp:
            shape_file = Path(tmp) / "shape.json"
            self.assertEqual(
                self.invoke("--port", str(self.port), "--save-shape", str(shape_file),
                            "--check-shape", str(shape_file))[0],
                2,
            )
            self.assertEqual(
                self.invoke("--port", str(self.port), "--ignore-field", "items[].price")[0],
                2,
            )
