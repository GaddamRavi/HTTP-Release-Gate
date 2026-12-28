"""Tests for response shape recording and drift detection (--save-shape / --check-shape)."""
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path

from http_release_gate.cli import main


class _ShapeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        payloads = {
            "/v1": {"items": [{"price": 19.99, "stock": 5, "secret": "do-not-save"}], "total": 1},
            "/v1-extra": {"items": [{"price": 12, "stock": 3, "secret": "still-here", "currency": "USD"}], "total": 1, "page": 1},
            "/v2-drift": {"items": [{"price": "19.99", "secret": "still-here"}], "total": 1},
            "/v1-empty": {"items": [], "total": 0},
            "/v1-partial-missing": {"items": [{"price": 10, "stock": 5, "secret": "a"}, {"stock": 2, "secret": "b"}], "total": 2},
            "/v1-optional-src": {"items": [{"price": 10, "note": "hi"}, {"price": 20}], "total": 2},
            "/v1-optional-ok": {"items": [{"price": 10}, {"price": 20}], "total": 2},
            "/nullable-ok": [None, {"a": 1}],
            "/nullable-missing": [None, {}],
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

    def test_partial_missing_array_item_field_is_blocked_and_optional_is_tracked(self):
        with tempfile.TemporaryDirectory() as tmp:
            shape_file = Path(tmp) / "shape.json"
            self.assertEqual(
                self.invoke("--port", str(self.port), "--route", "/v1", "--samples", "1",
                            "--save-shape", str(shape_file))[0],
                0,
            )
            # Item 1 has price, item 2 is missing price -> must block!
            code, out, _ = self.invoke(
                "--port", str(self.port), "--route", "/v1-partial-missing", "--samples", "1",
                "--check-shape", str(shape_file),
            )
            self.assertEqual(code, 1, out)
            self.assertIn("items[].price  missing", json.loads(out)["drift"])

            # Optional field in saved shape is marked optional and allowed to be omitted
            opt_file = Path(tmp) / "opt.json"
            self.assertEqual(
                self.invoke("--port", str(self.port), "--route", "/v1-optional-src", "--samples", "1",
                            "--save-shape", str(opt_file))[0],
                0,
            )
            saved = json.loads(opt_file.read_text(encoding="utf-8"))
            self.assertTrue(saved["fields"]["items"]["items"]["fields"]["note"]["optional"])
            self.assertNotIn("optional", saved["fields"]["items"]["items"]["fields"]["price"])
            self.assertEqual(
                self.invoke("--port", str(self.port), "--route", "/v1-optional-ok", "--samples", "1",
                            "--check-shape", str(opt_file))[0],
                0,
            )

    def test_nullable_object_preserves_field_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            shape_file = Path(tmp) / "nullable.json"
            self.assertEqual(
                self.invoke("--port", str(self.port), "--route", "/nullable-ok", "--samples", "1",
                            "--save-shape", str(shape_file))[0],
                0,
            )
            saved = json.loads(shape_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["items"]["type"], ["null", "object"])
            self.assertIn("a", saved["items"]["fields"])

            code, out, _ = self.invoke(
                "--port", str(self.port), "--route", "/nullable-missing", "--samples", "1",
                "--check-shape", str(shape_file),
            )
            self.assertEqual(code, 1, out)
            self.assertIn("[].a  missing", json.loads(out)["drift"])

    def test_non_object_shape_nodes_report_path_and_exit_2(self):
        cases = [
            ([], "<root>"),
            ({"type": "object", "fields": {"price": None}}, "price"),
            ({"type": "array", "items": 42}, "[]"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            shape_file = Path(tmp) / "bad.json"
            for shape, path in cases:
                with self.subTest(path=path):
                    shape_file.write_text(json.dumps(shape), encoding="utf-8")
                    code, _, err = self.invoke("--port", str(self.port), "--check-shape", str(shape_file))
                    self.assertEqual(code, 2, err)
                    self.assertIn(f"invalid shape at {path}: expected object", err)
                    self.assertNotIn("Traceback", err)

    def test_malformed_nested_shape_file_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            for bad in [
                {"type": "object", "fields": {"a": {}}},
                {"type": "object"},
                {"type": "array"},
                {"type": "bogus"},
                {"type": "object", "fields": {"a": {"type": "number", "optional": "yes"}}},
            ]:
                shape_file = Path(tmp) / "bad.json"
                shape_file.write_text(json.dumps(bad), encoding="utf-8")
                code, _, err = self.invoke(
                    "--port", str(self.port), "--route", "/v1", "--samples", "1",
                    "--check-shape", str(shape_file),
                )
                self.assertEqual(code, 2, (bad, err))

    def test_action_gate_shape_inputs(self):
        import os
        import subprocess
        import sys
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            shape_file = Path(tmp) / "shape.json"
            outputs = Path(tmp) / "outputs"
            summary = Path(tmp) / "summary"
            env_save = dict(
                os.environ,
                CHECK_PORT=str(self.port), CHECK_ROUTE="/v1", CHECK_SAMPLES="1",
                CHECK_SAVE_SHAPE=str(shape_file),
                GITHUB_OUTPUT=str(outputs), GITHUB_STEP_SUMMARY=str(summary),
            )
            res_save = subprocess.run(
                [sys.executable, str(root / "tools/action_gate.py")],
                env=env_save, cwd=tmp, capture_output=True, text=True, timeout=10, check=False)
            self.assertEqual(res_save.returncode, 0, res_save.stderr)
            self.assertTrue(shape_file.exists())

            env_check = dict(
                os.environ,
                CHECK_PORT=str(self.port), CHECK_ROUTE="/v2-drift", CHECK_SAMPLES="1",
                CHECK_CHECK_SHAPE=str(shape_file),
                CHECK_IGNORE_FIELDS="items[].stock",
                GITHUB_OUTPUT=str(outputs), GITHUB_STEP_SUMMARY=str(summary),
            )
            res_check = subprocess.run(
                [sys.executable, str(root / "tools/action_gate.py")],
                env=env_check, cwd=tmp, capture_output=True, text=True, timeout=10, check=False)
            self.assertEqual(res_check.returncode, 1, res_check.stderr)
            text = summary.read_text(encoding="utf-8")
            self.assertIn("items[].price  was number, now string", text)
            self.assertNotIn("items[].stock", text)
