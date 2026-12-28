"""Exercise setup, artifacts, thresholds and response checks using local fixtures."""
import contextlib
import copy
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import yaml

from http_release_gate.cli import compare, main
from http_release_gate.suite import load_policy
from tools.ci_service import Products

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "examples" / "reports"


class LocalAPI(Products):
    def log_message(self, *_):
        pass


class StableTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.config = self.folder / "gate.yml"

    def invoke(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = main([str(arg) for arg in args])
            except SystemExit as exc:
                status = exc.code
        self.assertEqual(status, code, err.getvalue() + out.getvalue())
        return out.getvalue() if code != 2 else err.getvalue()

    def test_interactive_and_non_overwriting(self):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.folder)
        with patch("sys.stdin.isatty", return_value=True), patch("builtins.input", side_effect=[
                "8000", "/health", "/products", "products", "300", "y"]):
            self.invoke("init")
        port, rows = load_policy(self.config)
        self.assertEqual((port, rows[0].route, rows[1].key, rows[1].budget), (8000, "/health", "products", 300))
        workflow = Path(".github/workflows/http-release-gate.yml")
        content = workflow.read_text()
        self.assertIn("http-release-gate --validate-config gate.yml", content)
        self.assertEqual(yaml.safe_load(content)["permissions"], {"contents": "read"})
        self.invoke("init", "--port", 9000, code=2)
        self.assertEqual(load_policy(self.config)[0], 8000)
        self.config.unlink()
        self.invoke("init", "--github-actions", code=2)
        self.assertFalse(self.config.exists())
        self.assertEqual(workflow.read_text(), content)

    @patch("http_release_gate.cli.probe")
    def test_openapi_import_and_validate_without_traffic(self, probe):
        self.invoke("init", "--from-openapi", ROOT / "examples/openapi.yml", "--output", self.config)
        self.invoke("--validate-config", self.config)
        _, rows = load_policy(self.config)
        self.assertEqual([row.route for row in rows], ["/work", "/version"])
        self.assertEqual(rows[0].content_type, "application/json")
        self.assertEqual(rows[0].expected_statuses, (200,))
        probe.assert_not_called()

    def test_skip_unsafe_or_unresolved_routes(self):
        spec = self.folder / "openapi.json"
        get = {"responses": {"200": {}, "204": {}}}
        paths = {"/create": {"post": get}, "/private": {"get": dict(get, security=[{"auth": []}])},
                 "/read": {"get": get}, "/params": {"get": dict(get, parameters=[{}])},
                 "/ref": {"$ref": "https://example.invalid/spec"}, "/body": {"get": dict(get, requestBody={})},
                 "//other": {"get": get}, "/a/../b": {"get": get}, "/users/{id}": {"get": get}}
        spec.write_text(json.dumps({"openapi": "3.1.0", "paths": paths}))
        self.invoke("init", "--from-openapi", spec, "--output", self.config)
        _, rows = load_policy(self.config)
        self.assertEqual([(row.route, row.expected_statuses) for row in rows], [("/read", (200, 204))])
        self.config.unlink()
        spec.write_text(json.dumps({"openapi": "3.1.0", "security": [{"auth": []}], "paths": paths}))
        self.invoke("init", "--from-openapi", spec, "--output", self.config, code=2)
        self.assertFalse(self.config.exists())

    @patch("http_release_gate.cli.probe")
    def test_openapi_tag_filter_precedes_route_limit(self, probe):
        spec = self.folder / "openapi.json"
        public_get = {"responses": {"200": {}}}
        paths = {
            "/first": {"get": dict(public_get, tags=["other", "catalog"])},
            **{f"/misc-{i}": {"get": dict(public_get, tags=["Catalog"])} for i in range(19)},
            "/second": {"get": dict(public_get, tags=["catalog"])},
            "/private": {"get": dict(public_get, tags=["catalog"], security=[{"auth": []}])},
        }
        spec.write_text(json.dumps({"openapi": "3.1.0", "paths": paths}))
        self.invoke("init", "--from-openapi", spec, "--output", self.config, code=2)
        self.assertFalse(self.config.exists())
        self.invoke("init", "--from-openapi", spec, "--include-tag", "catalog", "--output", self.config)
        self.invoke("--validate-config", self.config)
        _, rows = load_policy(self.config)
        self.assertEqual([row.route for row in rows], ["/first", "/second"])
        probe.assert_not_called()

    @patch("http_release_gate.cli.probe")
    def test_openapi_tag_filter_rejects_invalid_selection_without_writing(self, probe):
        spec = self.folder / "openapi.json"
        # A malformed scalar tags value must not be interpreted as a list.
        paths = {f"/route-{i}": {"get": {"tags": ["catalog"], "responses": {"200": {}}}}
                 for i in range(21)}
        paths["/malformed"] = {"get": {"tags": "missing", "responses": {"200": {}}}}
        spec.write_text(json.dumps({"openapi": "3.1.0", "paths": paths}))
        for args in [
            ("--include-tag", "catalog"),
            ("--from-openapi", spec, "--include-tag", ""),
            ("--from-openapi", spec, "--include-tag", "   "),
            ("--from-openapi", spec, "--include-tag", "missing"),
            ("--from-openapi", spec, "--include-tag", "catalog"),
        ]:
            with self.subTest(args=args):
                self.invoke("init", *args, "--output", self.config, code=2)
                self.assertFalse(self.config.exists())
                self.config.write_text("original")
                self.invoke("init", *args, "--output", self.config, code=2)
                self.assertEqual(self.config.read_text(), "original")
                self.config.unlink()
        probe.assert_not_called()

    @patch("http_release_gate.cli.probe")
    def test_offline_errors_are_safe_and_indexed(self, probe):
        report = self.folder / "report.html"
        for field in ["samples: private-value", "typo: private-value", "require-header: 'private-value:'"]:
            self.config.write_text(f"port: 8000\nendpoints:\n  - route: /a\n  - route: /b\n    {field}\n")
            msg = self.invoke("--validate-config", self.config, code=2)
            self.assertIn("endpoint 2", msg)
            self.assertNotIn("private-value", msg)
        for invalid in ["port: 1\nport: 2\n", " " * 65537, "port: 1\nendpoints: &x [{route: /a}]"]:
            self.config.write_text(invalid)
            self.invoke("--validate-config", self.config, code=2)
        self.invoke("init", "--output", self.folder / "good.yml")
        self.invoke("--html", report, "--validate-config", self.folder / "good.yml", code=2)
        self.assertFalse(report.exists())
        probe.assert_not_called()

    def test_headers_and_suite(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), LocalAPI) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                params = ["--port", server.server_port, "--route", "/work", "--samples", 2, "--keep-alive"]
                self.invoke(*params, "--expect-content-type", "Application/JSON", "--require-header", "CONTENT-length")
                for flag, value, code in [("--require-header", "X-Private", "missing_header"),
                                          ("--expect-content-type", "image/png", "content_type_mismatch")]:
                    out = self.invoke(*params, flag, value, code=1)
                    self.assertEqual(json.loads(out)["outcomes"], {code: 2})
                    self.assertNotIn(value, out)
                self.config.write_text(f"port: {server.server_port}\nendpoints:\n"
                                       "  - route: /login\n    samples: 1\n    expect-content-type: application/json\n"
                                       "  - route: /work\n    samples: 1\n    require-header: Content-Length\n")
                out = json.loads(self.invoke("--config", self.config, code=1))
                self.assertEqual([row["decision"] for row in out["endpoints"]], ["block", "pass"])
            finally:
                server.shutdown()
                thread.join()

    @patch("http_release_gate.cli.probe")
    def test_bad_options_prevent_requests(self, probe):
        for args in [("--max-p95-increase-ms", 0), ("--baseline-port", 8001, "--max-p95-increase-ms", -1),
                     ("--expect-content-type", "bad value"), ("--require-header", "a\nb")]:
            self.invoke("--port", 8000, *args, code=2)
        probe.assert_not_called()

    def test_live_p95_boundaries_and_failed_baseline(self):
        base = {"decision": "pass", "p95_ms": 100.05, "samples": 2, "outcomes": {"ok": 2}}
        for ms, result in [(99, "pass"), (150.05, "pass"), (150.050001, "block")]:
            report = compare(base, dict(base, p95_ms=ms), 0, 50)
            self.assertEqual(report["decision"], result)
        self.assertEqual(compare(dict(base, decision="block", p95_ms=None), base, 0, 500)["decision"], "block")
        self.assertEqual(compare(base, dict(base, p95_ms=250), 0)["decision"], "pass")
        with patch("http_release_gate.cli.probe", return_value="ok"), patch(
                "http_release_gate.cli.time.perf_counter_ns", side_effect=[0, 100000000, 0, 151000000]):
            out = self.invoke("--baseline-port", 8001, "--port", 8002, "--samples", 1, "--format", "text",
                              "--max-p95-increase-ms", 50, code=1)
            self.assertIn("p95 increased by 51.0 ms", out)

    @patch("http_release_gate.cli.probe")
    def test_offline_comparison(self, probe):
        old = REPORTS / "pass.json"
        new = self.folder / "new.json"
        args = ["compare", old, new, "--max-p95-increase-ms", 50, "--format", "json"]
        for ms, code in [(90, 0), (150, 0), (150.000001, 1)]:
            payload = json.loads(old.read_text())
            payload["checks"][0]["p95_ms"] = ms
            new.write_text(json.dumps(payload))
            out = self.invoke(*args, code=code)
            self.assertEqual(json.loads(out)["decision"], "block" if code else "pass")
        payload["checks"][0].update(p95_ms=99, successes=19, success_pct=95)
        new.write_text(json.dumps(payload))
        self.assertEqual(json.loads(self.invoke(*args, code=1))["success_delta_pp"], -5)
        self.invoke(*args, "--max-drop-pp", 5)
        for left, right in [(old, REPORTS / "block.json"), (REPORTS / "block.json", old)]:
            self.invoke("compare", left, right, "--max-drop-pp", 100, code=1)
            self.assertIn("WOULD BLOCK", self.invoke("compare", left, right, "--report-only"))
        probe.assert_not_called()

    def test_bad_reports(self):
        old = REPORTS / "pass.json"
        new = self.folder / "new.json"
        base = json.loads(old.read_text())
        for key, value in [("samples", 1), ("p95_ms", None), ("minimum_pct", 80), ("success_pct", False)]:
            bad = copy.deepcopy(base)
            bad["checks"][0][key] = value
            new.write_text(json.dumps(bad))
            self.invoke("compare", old, new, code=2)
        for text in ['{"secret":', '{"x":1,"x":2}', " " * 65537, (REPORTS / "skipped.json").read_text(),
                     json.dumps(dict(base, schema_version=2)), json.dumps(dict(base,kind="suite"))]:
            new.write_text(text)
            self.invoke("compare", old, new, "--report-only", code=2)

    def test_schema_and_redaction(self):
        try:
            from jsonschema import Draft202012Validator
        except ImportError:
            self.skipTest("install the dev extra to validate the JSON Schema")
        schema = json.loads((ROOT / "docs/report-v1.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        validate = Draft202012Validator(schema).validate
        for file in REPORTS.glob("*.json"):
            validate(json.loads(file.read_text()))
        self.config.write_text("port: 1\nendpoints: [{route: /secret, name: secret}]\n")
        for options, outcome, code in [([], "ok", 0), (["--config", self.config], "http_503", 1),
                                       (["--baseline-port", 2], "ok", 0), ([], "transport_error", 1)]:
            start = [] if "--config" in options else ["--port", 1, "--work", "/secret"]
            with patch("http_release_gate.cli.probe", return_value=outcome):
                raw = self.invoke(*start, *options, "--format", "json-v1", code=code)
            validate(json.loads(raw))
            self.assertNotIn("secret", raw)

    @patch("http_release_gate.cli.probe")
    def test_logical_check_id_validation_and_comparison(self, probe):
        base = json.loads((REPORTS / "pass.json").read_text())
        blocked = json.loads((REPORTS / "block.json").read_text())
        legacy_base = dict(base)
        legacy_base.pop("check_id")
        legacy_new = copy.deepcopy(legacy_base)
        legacy_new["checks"][0]["p95_ms"] = 110

        left = self.folder / "left.json"
        right = self.folder / "right.json"

        # Two legacy reports without check_id remain comparable.
        left.write_text(json.dumps(legacy_base))
        right.write_text(json.dumps(legacy_new))
        self.assertEqual(json.loads(self.invoke("compare", left, right, "--format", "json"))["decision"], "pass")

        # Matching IDs: blocked candidate still blocks (and warns under --report-only).
        left.write_text(json.dumps(base))
        right.write_text(json.dumps(blocked))
        self.invoke("compare", left, right, "--max-drop-pp", 100, code=1)
        self.assertIn("WOULD BLOCK", self.invoke("compare", left, right, "--report-only"))

        # Unequal IDs and one-sided IDs exit 2 before settings/threshold evaluation, even with --report-only.
        other = copy.deepcopy(base)
        other["check_id"] = "checkout-pay"
        other["settings"]["timeout_ms"] = 3000
        for first, second in [
            (base, other),
            (other, base),
            (base, legacy_base),
            (legacy_base, base),
        ]:
            with self.subTest(first=first.get("check_id"), second=second.get("check_id")):
                left.write_text(json.dumps(first))
                right.write_text(json.dumps(second))
                msg = self.invoke("compare", left, right, "--report-only", code=2)
                self.assertIn("check_id", msg)
                self.assertNotIn("checkout-pay", msg)

        # Invalid identifiers rejected in CLI without echoing raw value and rejected in saved reports.
        invalid_ids = [
            "",
            " ",
            ".leading",
            "-leading",
            "_leading",
            "a" * 65,
            "has space",
            "https://example.invalid/secret",
            "a/b",
            "a:b",
            "a?secret=1",
            "a\nb",
            "a\n",
            "café",
        ]
        for bad_id in invalid_ids:
            with self.subTest(bad_id=bad_id):
                msg = self.invoke("--port", 8000, "--check-id", bad_id, code=2)
                self.assertIn("check-id", msg)
                if len(bad_id) > 3 and bad_id.strip():
                    self.assertNotIn(bad_id, msg)
                bad_report = dict(base, check_id=bad_id)
                right.write_text(json.dumps(bad_report))
                self.invoke("compare", left, right, "--report-only", code=2)

        for non_str in (None, 123, True, ["catalog-list"]):
            with self.subTest(non_str=non_str):
                right.write_text(json.dumps(dict(base, check_id=non_str)))
                self.invoke("compare", left, right, "--report-only", code=2)

        # Disallow --check-id on suites and live comparisons before traffic.
        self.config.write_text("port: 8000\nendpoints: [{route: /work}]\n")
        for args in [
            ("--config", self.config, "--check-id", "catalog-list"),
            ("--port", 8000, "--baseline-port", 8001, "--check-id", "catalog-list"),
            ("--demo", "drift", "--check-id", "catalog-list"),
            ("--interactive", "--check-id", "catalog-list"),
        ]:
            with self.subTest(args=args):
                self.invoke(*args, code=2)
        probe.assert_not_called()

        # Valid bounded IDs (including 1-char and 64-char) are emitted on single json-v1 reports only.
        for valid_id in ("a", "catalog-list_1.2", "A" * 64):
            with self.subTest(valid_id=valid_id), patch("http_release_gate.cli.probe", return_value="ok"):
                raw = json.loads(self.invoke("--port", 8000, "--check-id", valid_id, "--format", "json-v1"))
                self.assertEqual(raw["check_id"], valid_id)
        with patch("http_release_gate.cli.probe", return_value="ok"):
            unlabeled = json.loads(self.invoke("--port", 8000, "--format", "json-v1"))
            self.assertNotIn("check_id", unlabeled)

