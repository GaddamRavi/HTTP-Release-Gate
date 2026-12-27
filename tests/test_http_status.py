"""The gate accepts only HTTP 200, even when the response carries a valid body."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import unittest

from http_release_gate.cli import check

BODY = b'{"products":[]}'


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        if self.path == "/no_content":
            self.send_response(204)
            self.end_headers()
            return
        if self.path == "/partial":
            # A partial response whose body is valid JSON with the required key.
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 0-{len(BODY) - 1}/{len(BODY) * 2}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *args):
        pass


class StatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_port
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join()
        cls.server.server_close()

    def gate(self, path, key="products"):
        return check(self.port, None, path, 3, 100, key)

    def test_200_control_passes(self):
        result = self.gate("/ok")
        self.assertEqual(result["decision"], "pass")
        self.assertEqual(result["outcomes"], {"ok": 3})
        self.assertEqual(result["failures"], [])

    def test_204_is_a_failure(self):
        for key in (None, "products"):
            with self.subTest(required_key=key):
                result = self.gate("/no_content", key)
                self.assertEqual(result["decision"], "block")
                self.assertEqual(result["outcomes"], {"http_204": 3})
                self.assertEqual(result["success_pct"], 0)

    def test_206_with_valid_partial_body_is_a_failure(self):
        for key in (None, "products"):
            with self.subTest(required_key=key):
                result = self.gate("/partial", key)
                self.assertEqual(result["decision"], "block")
                self.assertEqual(result["outcomes"], {"http_206": 3})
                self.assertEqual(
                    result["failures"],
                    [{"request": n, "outcome": "http_206"} for n in (1, 2, 3)],
                )


if __name__ == "__main__":
    unittest.main()
