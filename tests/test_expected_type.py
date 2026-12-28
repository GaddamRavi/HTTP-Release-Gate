"""Typed field contracts through the CLI, YAML policy and Action bridge."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path

import yaml

from http_release_gate.cli import main


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        body = json.dumps({"order": {"zero": 0, "decimal": 2.5, "flag": True, "empty": [],
                                     "object": {}, "nothing": None, "text": "42",
                                     "private": "fixture-private-value"}}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class ExpectedTypeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.server.paths = []
        worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(cls.server.shutdown)

    def run_cli(self, *args):
        output, errors = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            try:
                status = main(list(args))
            except SystemExit as exc:
                status = exc.code
        return subprocess.CompletedProcess(args, status, output.getvalue(), errors.getvalue())

    def check_key(self, key, kind, *more):
        return self.run_cli("--port", str(self.server.server_port), "--route", "/order",
                            "--samples", "1", "--require-key", "order." + key,
                            "--expect-type", kind, *more)

    def test_nested_types_and_missing_key(self):
        for key, kind, outcome in (
            ("zero", "integer", "ok"), ("zero", "number", "ok"),
            ("decimal", "number", "ok"), ("decimal", "integer", "type_mismatch"),
            ("flag", "boolean", "ok"), ("flag", "integer", "type_mismatch"),
            ("flag", "number", "type_mismatch"), ("nothing", "null", "ok"),
            ("nothing", "integer", "type_mismatch"), ("empty", "array", "ok"),
            ("object", "object", "ok"), ("text", "integer", "type_mismatch"),
            ("text", "string", "ok"), ("private", "array", "type_mismatch"),
            ("missing", "null", "missing_key"),
        ):
            with self.subTest(key=key, kind=kind):
                result = self.check_key(key, kind)
                self.assertEqual(result.returncode, int(outcome != "ok"), result.stderr)
                self.assertEqual(json.loads(result.stdout)["outcomes"], {outcome: 1})
                self.assertNotIn("fixture-private-value", result.stdout + result.stderr)

    def test_compatible_assertions(self):
        for key, kind, args, outcome in (
            ("zero", "number", ("--expect-json", "0"), "ok"),
            ("zero", "integer", ("--expect-json", "7"), "value_mismatch"),
            ("empty", "array", ("--max-items", "0"), "ok"),
            ("empty", "array", ("--min-items", "1"), "items_out_of_range"),
        ):
            with self.subTest(key=key, args=args):
                result = self.check_key(key, kind, *args)
                self.assertEqual(result.returncode, int(outcome != "ok"), result.stderr)
                self.assertEqual(json.loads(result.stdout)["outcomes"], {outcome: 1})

    def test_invalid_cli_options_send_no_requests(self):
        before = len(self.server.paths)
        for args in (("--expect-type", "integer"),
                     ("--require-key", "id", "--expect-type", "other"),
                     ("--require-key", "id", "--expect-type", "number", "--expect-json", "true"),
                     ("--require-key", "id", "--expect-type", "object", "--min-items", "0")):
            with self.subTest(args=args):
                result = self.run_cli("--port", str(self.server.server_port), "--route", "/order", *args)
                self.assertEqual(result.returncode, 2)
        self.assertEqual(len(self.server.paths), before)

    def test_policy_executes_types_and_rejects_incompatible_later_endpoints(self):
        with tempfile.TemporaryDirectory() as temp:
            policy = Path(temp) / "gate.yml"
            first = (f"port: {self.server.server_port}\nendpoints:\n  - route: /order\n"
                     "    samples: 1\n    require-key: order.nothing\n    expect-type: 'null'\n")
            second = "  - route: /order\n    samples: 1\n    require-key: order.text\n"
            policy.write_text(first + second + "    expect-type: integer\n")
            result = self.run_cli("--config", str(policy))
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual([e["outcomes"] for e in json.loads(result.stdout)["endpoints"]],
                             [{"ok": 1}, {"type_mismatch": 1}])
            before = len(self.server.paths)
            for extra in ("    expect-type: null\n", "    expect-type: invalid\n",
                          "    expect-type: boolean\n    max-items: 4\n"):
                with self.subTest(extra=extra):
                    policy.write_text(first + second + extra)
                    self.assertEqual(self.run_cli("--config", str(policy)).returncode, 2)
            self.assertEqual(len(self.server.paths), before)

    def test_action_bridge_forwards_expected_type(self):
        root = Path(__file__).resolve().parents[1]
        definition = yaml.safe_load((root / "action.yml").read_text())
        self.assertIn("expect-type", definition["inputs"])
        self.assertTrue(any(step.get("env", {}).get("CHECK_EXPECT_TYPE") == "${{ inputs.expect-type }}"
                            for step in definition["runs"]["steps"]))
        with tempfile.TemporaryDirectory() as temp:
            env = {**os.environ, "CHECK_PORT": str(self.server.server_port), "CHECK_ROUTE": "/order",
                   "CHECK_KEY": "order.text", "CHECK_EXPECT_TYPE": "integer", "CHECK_SAMPLES": "1",
                   "GITHUB_OUTPUT": str(Path(temp) / "output"),
                   "GITHUB_STEP_SUMMARY": str(Path(temp) / "summary")}
            result = subprocess.run([sys.executable, str(root / "tools/action_gate.py")],
                                    env=env, capture_output=True, text=True, timeout=15, check=False)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)["outcomes"], {"type_mismatch": 1})
