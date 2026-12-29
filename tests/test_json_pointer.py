"""RFC 6901 pointers through the single-route CLI."""
import json
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO

from http_release_gate.cli import main

BODY = json.dumps({
    "items": [{"state": "private-stale"}, {"state": None}],
    "a/b": {"m~n": 1, "~1": 2},
    "0": "text", "": "blank", "zero": 0, "flag": False,
}).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        body = {"/broken": b"{", "/scalar": b"7"}.get(self.path, BODY)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class JsonPointerTests(unittest.TestCase):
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
                status = main(["--port", str(self.server.server_port), *args])
            except SystemExit as exc:
                status = exc.code
        return status, output.getvalue(), errors.getvalue()

    def assert_outcome(self, outcome, *args, route="/items"):
        status, output, errors = self.run_cli("--route", route, "--samples", "1", *args)
        self.assertEqual(status, int(outcome != "ok"), errors)
        self.assertEqual(json.loads(output)["outcomes"], {outcome: 1})
        return output + errors

    def test_values_at_a_pointer(self):
        for pointer, expected, outcome in (
            ("/items/0/state", '"private-stale"', "ok"),
            ("/items/0/state", '"ready"', "value_mismatch"),
            ("/items/1/state", "null", "ok"),
            ("/items/1/state", '"ready"', "value_mismatch"),
            ("/items/0/other", "null", "missing_key"),
            ("/a~1b/m~0n", "1", "ok"),
            ("/a~1b/~01", "2", "ok"),
            ("/0", '"text"', "ok"),
            ("/", '"blank"', "ok"),
            ("/zero", "0", "ok"),
            ("/zero", "false", "value_mismatch"),
            ("/flag", "false", "ok"),
            ("/flag", "0", "value_mismatch"),
        ):
            with self.subTest(pointer=pointer, expected=expected):
                self.assert_outcome(outcome, "--json-pointer", pointer, "--expect-json", expected)

    def test_presence_without_an_expected_value(self):
        for pointer, outcome in (("/items/1/state", "ok"), ("/items", "ok"), ("/items/1/state/x", "missing_key")):
            with self.subTest(pointer=pointer):
                self.assert_outcome(outcome, "--json-pointer", pointer)

    def test_only_an_index_inside_the_array_matches(self):
        for token in ("2", "-1", "-", "00", "01", "+0", "0.0", "٠", "", "state", "9" * 5000):
            with self.subTest(token=token[:9]):
                self.assert_outcome("missing_key", "--json-pointer", f"/items/{token}")

    def test_whole_document_and_invalid_json(self):
        self.assert_outcome("ok", "--json-pointer", "", "--expect-json", "7", route="/scalar")
        self.assert_outcome("missing_key", "--json-pointer", "/a", route="/scalar")
        self.assert_outcome("invalid_json", "--json-pointer", "/a", route="/broken")

    def test_reports_hold_neither_pointer_nor_value(self):
        for output in ("json", "text", "markdown"):
            with self.subTest(output=output):
                status, *texts = self.run_cli("--route", "/items", "--samples", "1", "--format", output,
                                              "--json-pointer", "/items/0/state", "--expect-json", '"private-ready"')
                self.assertEqual(status, 1)
                for private in ("items/0", "private-stale", "private-ready"):
                    self.assertNotIn(private, "".join(texts))

    def test_invalid_options_send_no_requests(self):
        before = len(self.server.paths)
        route = ("--route", "/items")
        for args in (
            (*route, "--json-pointer", "items/0"),
            (*route, "--json-pointer", "/items~"),
            (*route, "--json-pointer", "/items/~2"),
            (*route, "--json-pointer", "/zero", "--require-key", "zero"),
            (*route, "--json-pointer", "/zero", "--expect-json", "[]"),
            (*route, "--json-pointer", "/zero", "--method", "HEAD"),
            ("--ready", "/ready", "--work", "/items", "--json-pointer", "/zero"),
        ):
            with self.subTest(args=args):
                status, _, errors = self.run_cli(*args)
                self.assertEqual(status, 2)
                self.assertNotIn("Traceback", errors)
        self.assertEqual(len(self.server.paths), before)


if __name__ == "__main__":
    unittest.main()
