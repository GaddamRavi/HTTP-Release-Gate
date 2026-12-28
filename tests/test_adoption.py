"""Exercise the public Action inputs and real CLI against a loopback service."""
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from xml.etree import ElementTree

import yaml

from http_release_gate.cli import main

ROOT = Path(__file__).resolve().parents[1]
ACTION = yaml.safe_load((ROOT / "action.yml").read_text(encoding="utf-8"))


class Fixture(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.calls.append((self.path, self.headers.get("Connection")))
        status = 200
        body = b'{"items":[]}'
        if self.path == "/ready":
            status = 503 if len(self.server.calls) == 1 else 200
        elif self.path == "/created":
            status = 201
            body = b'{"items":["private-value"]}'
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class AdoptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        cls.port = str(cls.server.server_port)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join()
        cls.server.server_close()

    def setUp(self):
        self.server.calls = []
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.config = self.folder / "gate.yml"
        self.config.write_text(f"""port: {self.port}
endpoints:
  - name: 'Products | API'
    route: /private-route
    require-key: items
    min-items: 1
    samples: 2
""", encoding="utf-8")

    def action(self, **inputs):
        # Resolve the actual manifest, including defaults, so a missing wire fails the test.
        values = {name: spec.get("default", "") for name, spec in ACTION["inputs"].items()}
        self.assertFalse(inputs.keys() - values.keys())
        values.update(inputs)
        env = {k: v for k, v in os.environ.items() if not k.startswith("CHECK_")}
        for key, expression in ACTION["runs"]["steps"][0]["env"].items():
            name = re.fullmatch(r"\$\{\{ inputs\.([\w-]+) \}\}", expression).group(1)
            env[key] = values[name]
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            outputs, summary = Path(tmp, "outputs"), Path(tmp, "summary")
            env.update(GITHUB_OUTPUT=str(outputs), GITHUB_STEP_SUMMARY=str(summary))
            result = subprocess.run([sys.executable, "-E", "-s", str(ROOT / "tools/action_gate.py")],
                                    text=True, env=env, cwd=tmp, capture_output=True, timeout=10)
            data = outputs.read_text().splitlines() if outputs.exists() else []
            self.outputs = dict(line.split("=", 1) for line in data)
            self.summary = summary.read_text(encoding="utf-8") if summary.exists() else ""
            return result

    def test_default_enforcement_and_explicit_preview(self):
        inputs = {"port": self.port, "route": "/private-route", "require-key": "items",
                  "samples": "4", "min-items": "1", "max-items": "3", "concurrency": "2",
                  "max-p99-ms": "60000", "max-error-pct": "0.25"}
        for flags, code in [({}, 1), ({"enforce": "false"}, 0)]:
            run = self.action(**inputs, **flags)
            self.assertEqual(run.returncode, code, run.stderr)
            report = json.loads(run.stdout)
            self.assertEqual(report["decision"], "block")
            self.assertEqual(report["outcomes"], {"items_out_of_range": 4})
            self.assertEqual(self.outputs["decision"], "block")
            self.assertEqual(self.outputs["enforced"], flags.get("enforce", "true"))
            self.assertEqual(float(self.outputs["p99-ms"]), report["p99_ms"])
            self.assertIn("Workers 2", self.summary)
            self.assertIn("Error limit 0.25%", self.summary)
            self.assertIn("4/4 requests", self.summary)
            self.assertIn("at least 1 and at most 3, observed 0", self.summary)
            self.assertNotIn("/private-route", self.summary + run.stdout + run.stderr)
            self.assertEqual("::warning::" in run.stderr, code == 0)
            self.assertEqual("WOULD BLOCK" in self.summary, code == 0)

    def test_keep_alive_retry_and_status(self):
        run = self.action(port=self.port, work="/created", samples="2", enforce="false", **{
            "ready-retries": "1", "ready-retry-delay-ms": "50", "keep-alive": "true",
            "expect-status": "201", "require-key": "items", "min-items": "1", "max-items": "1"})
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.outputs["decision"], "pass")
        self.assertEqual(self.outputs["p99-ms"], "")
        self.assertNotIn("::warning::", run.stderr)
        self.assertIn("PASS (report-only)", self.summary)
        self.assertEqual(self.server.calls, [("/ready", "close")] * 2 + [("/created", "keep-alive")] * 2)
        self.assertNotIn("private-value", run.stdout + self.summary)

    def test_invalid_input_never_becomes_advisory(self):
        for options in [{"enforce": "no"}, {"keep-alive": "no"}, {"min-items": "1"},
                        {"require-key": "items", "min-items": "0", "expect-json": "null"},
                        {"max-error-pct": "0", "min-pct": "90"}, {"max-p99-ms": "0"},
                        {"ready-retries": "1"}, {"concurrency": "2", "keep-alive": "true"}]:
            with self.subTest(options=options):
                run = self.action(**{"port": self.port, "route": "/work", "enforce": "false", **options})
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertFalse(self.outputs)
        self.assertFalse(self.server.calls)

    def test_invalid_suite_fails_before_traffic_in_preview(self):
        with self.config.open("a", encoding="utf-8") as policy:
            policy.write("    expect-json: 'true'\n")
        run = self.action(config=str(self.config), enforce="false")
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn("cannot be combined with array bounds", run.stderr)
        self.assertFalse(self.server.calls)
        self.assertFalse(self.outputs)

    def test_suite_preview_preserves_junit_and_rejects_overwrite(self):
        xml, html = self.folder / "gate.xml", self.folder / "gate.html"
        inputs = dict(config=str(self.config), enforce="false", junit=str(xml), html=str(html))
        run = self.action(**inputs)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.outputs, {"decision": "block", "enforced": "false"})
        self.assertFalse(json.loads(run.stdout)["enforced"])
        self.assertIn("Products \\| API", self.summary)
        self.assertIn("WOULD BLOCK", self.summary)
        self.assertIn("WOULD BLOCK", html.read_text(encoding="utf-8"))
        failure = ElementTree.parse(xml).find("testcase/failure")
        self.assertIn("observed 0", failure.get("message"))
        self.assertNotIn("/private-route", xml.read_text() + run.stdout + self.summary)
        again = self.action(**inputs)
        self.assertEqual(again.returncode, 2)
        self.assertFalse(self.outputs)

    def test_json_report_uses_same_measurements_for_every_decision(self):
        from jsonschema import Draft202012Validator
        schema = json.loads((ROOT / "docs/report-v1.schema.json").read_text())
        validate = Draft202012Validator(schema).validate
        for name, inputs, code, decision in [
            ("pass", {"port": self.port, "route": "/created", "expect-status": "201",
                      "require-key": "items", "require-header": "Content-Length",
                      "samples": "2"}, 0, "pass"),
            ("block", {"port": self.port, "route": "/private-route", "require-key": "items",
                       "min-items": "1", "samples": "2"}, 1, "block"),
            ("advisory", {"port": self.port, "route": "/private-route", "require-key": "items",
                          "min-items": "1", "samples": "2", "enforce": "false"}, 0, "block"),
            ("suite", {"config": str(self.config), "enforce": "false",
                       "junit": str(self.folder / "suite.xml"),
                       "html": str(self.folder / "suite.html")}, 0, "block"),
        ]:
            with self.subTest(name=name):
                self.server.calls.clear()
                target = self.folder / f"{name}.json"
                run = self.action(**inputs, **{"json-report": str(target)})
                self.assertEqual(run.returncode, code, run.stderr)
                report = json.loads(run.stdout)
                saved = json.loads(target.read_text(encoding="utf-8"))
                validate(saved)
                row = report["endpoints"][0] if "endpoints" in report else report
                self.assertEqual(saved["decision"], decision)
                self.assertEqual(saved["enforced"], inputs.get("enforce") != "false")
                self.assertEqual(saved["checks"][0]["samples"], 2)
                self.assertEqual(saved["checks"][0]["successes"], row["outcomes"].get("ok", 0))
                self.assertEqual(saved["checks"][0]["p95_ms"], row["p95_ms"])
                self.assertEqual(len(self.server.calls), 2)
                self.assertEqual(self.outputs["decision"], decision)
                if name == "suite":
                    self.assertTrue((self.folder / "suite.xml").is_file())
                    self.assertIn("WOULD BLOCK", (self.folder / "suite.html").read_text())
                for secret in ("/private-route", "/created", "private-value", "Products | API",
                               "127.0.0.1", "content-length"):
                    self.assertNotIn(secret.lower(), target.read_text(encoding="utf-8").lower())

    def test_json_report_saves_skipped_readiness_block(self):
        target = self.folder / "skipped.json"
        run = self.action(port=self.port, work="/created", samples="2", **{"json-report": str(target)})
        self.assertEqual(run.returncode, 1, run.stderr)
        saved = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(saved["decision"], "block")
        self.assertEqual(saved["checks"][0]["samples"], 0)
        self.assertIsNone(saved["checks"][0]["p95_ms"])
        self.assertEqual(len(self.server.calls), 1)

    def test_json_report_refuses_overwrite_and_invalid_configuration(self):
        target = self.folder / "saved.json"
        target.write_text("keep me", encoding="utf-8")
        inputs = {"port": self.port, "route": "/private-route", "samples": "1", "enforce": "false"}
        run = self.action(**inputs, **{"json-report": str(target)})
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertFalse(self.outputs)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep me")
        for invalid in (self.folder / "absent" / "report.json", self.folder):
            run = self.action(**inputs, **{"json-report": str(invalid)})
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertFalse(self.outputs)
        self.server.calls.clear()
        missing = self.folder / "invalid.json"
        run = self.action(**dict(inputs, samples="0"), **{"json-report": str(missing)})
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertFalse(missing.exists())
        self.assertFalse(self.server.calls)

    def test_json_report_for_live_comparison_and_saved_comparison(self):
        from jsonschema import Draft202012Validator
        schema = json.loads((ROOT / "docs/report-v1.schema.json").read_text())
        baseline = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        baseline.calls = []
        worker = threading.Thread(target=baseline.serve_forever, daemon=True)
        worker.start()
        try:
            target = self.folder / "comparison.json"
            run = self.action(port=self.port, route="/created", samples="2", **{
                "baseline-port": str(baseline.server_port), "expect-status": "201",
                "json-report": str(target)})
            self.assertEqual(run.returncode, 0, run.stderr)
            report = json.loads(run.stdout)
            saved = json.loads(target.read_text(encoding="utf-8"))
            Draft202012Validator(schema).validate(saved)
            self.assertEqual(saved["kind"], "comparison")
            self.assertEqual([r["p95_ms"] for r in saved["checks"]],
                             [report["baseline"]["p95_ms"], report["p95_ms"]])
            self.assertEqual(len(baseline.calls), 2)
            self.assertEqual(len(self.server.calls), 2)
        finally:
            baseline.shutdown()
            worker.join()
            baseline.server_close()
        for name in ("baseline", "candidate"):
            target = self.folder / f"{name}.json"
            run = self.action(port=self.port, route="/created", samples="2", **{
                "expect-status": "201", "json-report": str(target)})
            self.assertEqual(run.returncode, 0, run.stderr)
        before = len(self.server.calls)
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["compare", str(self.folder / "baseline.json"),
                                   str(self.folder / "candidate.json")]), 0)
        self.assertEqual(len(self.server.calls), before)

    def test_action_check_id_forwarding(self):
        for name, label in (("baseline", "catalog-list"), ("candidate", "catalog-list"), ("other", "checkout")):
            target = self.folder / f"{name}.json"
            run = self.action(port=self.port, route="/created", samples="2", **{
                "expect-status": "201", "json-report": str(target), "check-id": label})
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["check_id"], label)
        before = len(self.server.calls)
        with redirect_stdout(StringIO()):
            self.assertEqual(main(["compare", str(self.folder / "baseline.json"),
                                   str(self.folder / "candidate.json")]), 0)
        err = StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["compare", str(self.folder / "baseline.json"),
                      str(self.folder / "other.json"), "--report-only"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("check_id", err.getvalue())
        self.assertEqual(len(self.server.calls), before)

    def test_cli_human_reports_and_metrics_keep_the_block(self):
        for args, expected in [
            (["--demo", "login", "--format", "text"], "Check for a login page"),
            (["--demo", "drift", "--format", "markdown"], "WOULD BLOCK"),
            (["--demo", "login", "--format", "prometheus"], "release_check_passed 0"),
            (["--config", str(self.config), "--format", "markdown"], "Overall decision: WOULD BLOCK"),
            (["--config", str(self.config), "--format", "text"], "Overall WOULD BLOCK"),
        ]:
            out, err = StringIO(), StringIO()
            with self.subTest(args=args), redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(main([*args, "--report-only"]), 0)
                self.assertIn(expected, out.getvalue())
                self.assertIn("would block", err.getvalue())
