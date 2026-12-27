"""Tests for --min-items and --max-items JSON array bounds."""
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path

from http_release_gate.cli import main
from http_release_gate.request import Request, item_bound
from http_release_gate.suite import load_policy


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.calls.append(self.path)
        bodies = {
            "/three": b'{"products":["a","b","c"]}',
            "/empty": b'{"products":[]}',
            "/six": b'{"products":[1,2,3,4,5,6]}',
            "/object": b'{"products":{"a":1}}',
            "/nested": b'{"data":{"items":[1,2]}}',
            "/secret": b'{"products":["secret-value-xyz"]}',
        }
        body = bodies.get(self.path, b"{}")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class ItemBoundTests(unittest.TestCase):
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
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.policy = Path(temp.name) / "gate.yml"

    def invoke(self, *args):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            try:
                status = main(list(args))
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue()

    def single(self, route, *extra):
        return self.invoke("--port", str(self.port), "--route", route, "--samples", "1", *extra)

    def test_bounds_are_inclusive(self):
        for bounds in (["--min-items", "3"], ["--max-items", "3"], ["--min-items", "3", "--max-items", "3"]):
            with self.subTest(bounds=bounds):
                code, out = self.single("/three", "--require-key", "products", *bounds)
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out)["outcomes"], {"ok": 1})

    def test_too_few_and_too_many_items(self):
        code, out = self.single("/empty", "--require-key", "products", "--min-items", "1")
        self.assertEqual(code, 1, out)
        report = json.loads(out)
        self.assertEqual(report["outcomes"], {"items_out_of_range": 1})
        self.assertEqual(report["decision"], "block")

        code, out = self.single("/three", "--require-key", "products", "--min-items", "4")
        self.assertEqual(code, 1, out)
        self.assertEqual(json.loads(out)["outcomes"], {"items_out_of_range": 1})

        code, out = self.single("/six", "--require-key", "products", "--max-items", "5")
        self.assertEqual(code, 1, out)
        self.assertEqual(json.loads(out)["outcomes"], {"items_out_of_range": 1})

    def test_non_array_value_is_reported_separately(self):
        code, out = self.single("/object", "--require-key", "products", "--min-items", "0")
        self.assertEqual(code, 1, out)
        self.assertEqual(json.loads(out)["outcomes"], {"not_an_array": 1})

        code, out = self.single("/object", "--require-key", "products", "--max-items", "10")
        self.assertEqual(code, 1, out)
        self.assertEqual(json.loads(out)["outcomes"], {"not_an_array": 1})

    def test_nested_key_and_zero_minimum(self):
        code, out = self.single("/nested", "--require-key", "data.items", "--min-items", "2", "--max-items", "2")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["outcomes"], {"ok": 1})

        code, out = self.single("/empty", "--require-key", "products", "--min-items", "0")
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["outcomes"], {"ok": 1})

    def test_cli_validation_errors_exit_2(self):
        cases = [
            (["--require-key", "products", "--min-items", "-1"], "--min-items"),
            (["--require-key", "products", "--max-items", "-2"], "--max-items"),
            (["--require-key", "products", "--min-items", "abc"], "min-items"),
            (["--min-items", "1"], "--require-key"),
            (["--max-items", "1"], "--require-key"),
            (["--require-key", "products", "--min-items", "5", "--max-items", "2"], "greater"),
        ]
        for args, needle in cases:
            with self.subTest(args=args):
                code, out = self.single("/three", *args)
                self.assertEqual(code, 2, out)
                self.assertIn(needle, out)
        self.assertEqual(self.server.calls, [])

    def test_output_never_includes_array_values(self):
        code, out = self.single("/secret", "--require-key", "products", "--max-items", "0")
        self.assertEqual(code, 1, out)
        self.assertNotIn("secret-value-xyz", out)
        self.assertIn("items_out_of_range", out)

    def test_suite_policy_supports_item_bounds(self):
        self.policy.write_text(f"""port: {self.port}
endpoints:
  - route: /three
    samples: 1
    require-key: products
    min-items: 2
    max-items: 3
  - route: /empty
    samples: 1
    require-key: products
    min-items: 1
  - route: /object
    samples: 1
    require-key: products
    max-items: 3
""", encoding="utf-8")
        code, out = self.invoke("--config", str(self.policy))
        self.assertEqual(code, 1, out)
        data = json.loads(out)
        self.assertEqual(data["endpoints"][0]["outcomes"], {"ok": 1})
        self.assertEqual(data["endpoints"][1]["outcomes"], {"items_out_of_range": 1})
        self.assertEqual(data["endpoints"][2]["outcomes"], {"not_an_array": 1})

    def test_suite_policy_rejects_bad_item_bounds_before_traffic(self):
        base = "port: 8001\nendpoints://n  - route: /three\n"
        bad_rows = [
            "    min-items: -1\n    require-key: products\n",
            "    min-items: '2'\n    require-key: products\n",
            "    min-items: true\n    require-key: products\n",
            "    max-items: 1.5\n    require-key: products\n",
            "    min-items: 1\n",
            "    max-items: 2\n",
            "    min-items: 4\n    max-items: 2\n    require-key: products\n",
        ]
        for row in bad_rows:
            with self.subTest(row=row):
                self.policy.write_text(base + row, encoding="utf-8")
                code, out = self.invoke("--config", str(self.policy))
                self.assertEqual(code, 2, out)
        self.assertEqual(self.server.calls, [])


class ItemBoundValidationTests(unittest.TestCase):
    def test_item_bound_accepts_zero_and_positive_integers(self):
        self.assertEqual(item_bound(0, "min-items"), 0)
        self.assertEqual(item_bound(12, "max-items"), 12)

    def test_item_bound_rejects_bool_string_and_negative(self):
        for bad in (True, False, "1", 1.0, -1, None):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                item_bound(bad, "min-items")

    def test_request_defaults_keep_bounds_off(self):
        request = Request()
        self.assertIsNone(request.min_items)
        self.assertIsNone(request.max_items)

    def test_load_policy_parses_bounds(self):
        with tempfile.TemporaryDirectory() as folder:
            policy = Path(folder) / "gate.yml"
            policy.write_text(
                "port: 8001\n"
                "endpoints:\n"
                "  - route: /x\n"
                "    require-key: items\n"
                "    min-items: 0\n"
                "    max-items: 7\n",
                encoding="utf-8",
            )
            port, endpoints = load_policy(str(policy))
        self.assertEqual(port, 8001)
        self.assertEqual((endpoints[0].min_items, endpoints[0].max_items), (0, 7))


if __name__ == "__main__":
    unittest.main()
