"""Check what actually crosses the loopback connection and reaches CI logs."""
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "Bearer synthetic-test-value"
BODY = '{"item":"synthetic-preview"}'
ROUTE = "/catalog?tag=green&tag=a%2Bb&empty="


class Capture(BaseHTTPRequestHandler):
    def do_GET(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.sent.append((self.command, self.path, self.headers.get("Authorization"),
                                 self.headers.get("Content-Type"), body))
        self.server.headers.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(302 if self.path == "/redirect" else 200)
        if self.path == "/redirect":
            self.send_header("Location", "/other")
        self.end_headers()
        self.wfile.write(b'{"products":[]}')

    do_POST = do_GET
    do_HEAD = do_GET

    def log_message(self, *args):
        pass


@contextmanager
def fixture(tls=None):
    with HTTPServer(("127.0.0.1", 0), Capture) as server:
        if tls:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        server.sent = []
        server.headers = []
        worker = threading.Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


class Requests(unittest.TestCase):
    def invoke(self, server, *args, **env):
        result = subprocess.run([sys.executable, "-m", "http_release_gate", "--port",
                                 str(server.server_port), *args], cwd=ROOT, env={**os.environ, **env},
                                capture_output=True, text=True, timeout=10, check=False)
        self.assert_private(result.stdout + result.stderr)
        return result

    def assert_private(self, output):
        for value in [ROUTE, "synthetic-test-value", "synthetic-preview"]:
            self.assertNotIn(value, output)

    def test_single_route_and_query(self):
        with fixture() as server:
            result = self.invoke(server, "--route", ROUTE)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["ready"], "skipped")
            self.assertEqual(server.sent, [("GET", ROUTE, None, None, b"")] * 20)
            result = self.invoke(server, "--route", ROUTE, "--format", "prometheus")
            self.assertIn("release_check_ready NaN", result.stdout)

    def test_credentials_only_on_work_never_follow_redirects(self):
        with fixture() as server:
            result = self.invoke(server, "--work", "/redirect", "--samples", "1",
                                 "--auth-env", "TEST_AUTH", TEST_AUTH=TOKEN)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["outcomes"], {"http_302": 1})
            self.assertEqual(server.sent, [("GET", "/ready", None, None, b""),
                                           ("GET", "/redirect", TOKEN, None, b"")])

    def test_post_defaults_to_one_request_and_private_report(self):
        with fixture() as server, tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.html"
            result = self.invoke(server, "--work", ROUTE, "--method", "POST", "--json-env", "DATA",
                                 "--auth-env", "TEST_AUTH", "--format", "text", "--html", str(report),
                                 "--require-key", "products", TEST_AUTH=TOKEN, DATA=BODY)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PASS", result.stdout)
            self.assert_private(report.read_text(encoding="utf-8"))
            self.assertEqual(server.sent, [("GET", "/ready", None, None, b""),
                                           ("POST", ROUTE, TOKEN, "application/json", BODY.encode())])

    def test_head_checks_status_without_a_body(self):
        with fixture() as server:
            result = self.invoke(server, "--route", ROUTE, "--method", "HEAD", "--samples", "1")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(server.sent, [("HEAD", ROUTE, None, None, b"")])

    def test_invalid_inputs_send_nothing(self):
        with fixture() as server:
            for route in ["//host", "http://remote/", "/#frag", "/a b", "/x?x=1\r\nX:1",
                          "/bad%ZZ", "/bad%", "/back\\slash", "/café"]:
                with self.subTest(route=route):
                    self.assertEqual(self.invoke(server, "--route", route).returncode, 2)
            for opts in [("--route", ROUTE, "--work", "/work"), ("--route", ROUTE, "--ready", "/ready"),
                         ("--method", "POST"), ("--json-env", "DATA"), ("--ca-file", "unused"),
                         ("--auth-env", "TEST_AUTH", "--baseline-port", "1"),
                         ("--method", "POST", "--json-env", "DATA", "--baseline-port", "1"),
                         ("--method", "HEAD", "--json-env", "DATA"),
                         ("--method", "HEAD", "--require-key", "products"),
                         ("--auth-env", TOKEN), ("--https", "--ca-file", "/no-such-bundle.pem")]:
                with self.subTest(options=opts):
                    result = self.invoke(server, *opts, DATA=BODY, TEST_AUTH=TOKEN)
                    self.assertEqual(result.returncode, 2, result.stderr)
            for bad in ["", " ", TOKEN + "\r\nX: injected", TOKEN + "\x7f", "a" * 8193]:
                result = self.invoke(server, "--auth-env", "TEST_AUTH", TEST_AUTH=bad)
                self.assertEqual(result.returncode, 2)
            for bad in ["", BODY + "!", "NaN", '"'+ "a" * 65536 + '"']:
                result = self.invoke(server, "--method", "POST", "--json-env", "DATA", DATA=bad)
                self.assertEqual(result.returncode, 2)
            self.assertEqual(server.sent, [])

    def test_action_summary_and_missing_secret(self):
        with fixture() as server, tempfile.TemporaryDirectory() as tmp:
            output, summary = Path(tmp) / "outputs", Path(tmp) / "summary"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("CHECK_", "HTTP_RELEASE_GATE_"))}
            env.update(CHECK_ROUTE=ROUTE, CHECK_PORT=str(server.server_port), CHECK_METHOD="POST",
                       CHECK_AUTH="true", HTTP_RELEASE_GATE_JSON=BODY, CHECK_SAMPLES="2",
                       GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary))
            command = [sys.executable, str(ROOT / "tools/action_gate.py")]
            for flag in ["yes", "true"]:
                env["CHECK_AUTH"] = flag
                result = subprocess.run(command, env=env, capture_output=True, text=True, cwd=tmp, timeout=10, check=False)
                self.assertEqual(result.returncode, 2)
                self.assert_private(result.stdout + result.stderr)
            self.assertEqual(server.sent, [])
            env["HTTP_RELEASE_GATE_AUTHORIZATION"] = TOKEN
            result = subprocess.run(command, env=env, capture_output=True, text=True, cwd=tmp, timeout=10, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(server.sent, [("POST", ROUTE, TOKEN, "application/json", BODY.encode())] * 2)
            self.assertIn("decision=pass", output.read_text())
            self.assertIn("skipped", summary.read_text(encoding="utf8"))
            self.assert_private(result.stdout + result.stderr + output.read_text() + summary.read_text(encoding="utf8"))

    def test_action_head_method(self):
        with fixture() as server, tempfile.TemporaryDirectory() as tmp:
            output, summary = Path(tmp) / "outputs", Path(tmp) / "summary"
            env = {k: v for k, v in os.environ.items() if not k.startswith(("CHECK_", "HTTP_RELEASE_GATE_"))}
            env.update(CHECK_ROUTE=ROUTE, CHECK_PORT=str(server.server_port), CHECK_METHOD="HEAD",
                       CHECK_SAMPLES="1", GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=str(summary))
            result = subprocess.run([sys.executable, str(ROOT / "tools/action_gate.py")], env=env,
                                    capture_output=True, text=True, cwd=tmp, timeout=10, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(server.sent, [("HEAD", ROUTE, None, None, b"")])

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl to generate an ephemeral certificate")
    def test_https_requires_trust_and_correct_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            key, cert = Path(tmp) / "key.pem", Path(tmp) / "cert.pem"
            for ip in ("127.0.0.1", "127.0.0.2"):
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                                "-subj", "/CN=fixture", "-addext", "subjectAltName=IP:" + ip,
                                "-keyout", str(key), "-out", str(cert)], capture_output=True, check=True)
                tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
                tls.minimum_version = ssl.TLSVersion.TLSv1_2
                tls.load_cert_chain(cert, key)
                with fixture(tls) as server:
                    args = ("--https", "--samples", "1", "--auth-env", "TEST_AUTH")
                    result = self.invoke(server, *args, TEST_AUTH=TOKEN)
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(server.sent, [])
                    result = self.invoke(server, *args, "--ca-file", str(cert), TEST_AUTH=TOKEN)
                    if ip == "127.0.0.1":
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual([r[2] for r in server.sent], [None, TOKEN])
                    else:
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual(server.sent, [])

    def test_custom_header_env_single_and_multiple_work_only(self):
        with fixture() as server, tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.html"
            result = self.invoke(
                server, "--work", "/work", "--samples", "1",
                "--header-env", "X-API-Key=TEST_KEY",
                TEST_KEY="synthetic-key-value",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(server.headers), 2)
            self.assertNotIn("x-api-key", server.headers[0])
            self.assertEqual(server.headers[1]["x-api-key"], "synthetic-key-value")
            self.assertEqual(server.headers[1]["connection"], "close")
            self.assertNotIn("synthetic-key-value", result.stdout + result.stderr)

            server.sent.clear()
            server.headers.clear()
            result = self.invoke(
                server, "--work", "/work", "--samples", "1",
                "--method", "POST", "--json-env", "DATA",
                "--auth-env", "TEST_AUTH",
                "--header-env", "X-API-Key=TEST_KEY",
                "--header-env", "X-Tenant=TEST_TENANT",
                "--format", "text", "--html", str(report),
                TEST_AUTH=TOKEN, DATA=BODY,
                TEST_KEY="synthetic-key-value", TEST_TENANT="synthetic-tenant-value",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(server.headers), 2)
            self.assertNotIn("x-api-key", server.headers[0])
            self.assertNotIn("x-tenant", server.headers[0])
            self.assertNotIn("authorization", server.headers[0])
            self.assertEqual(server.headers[1]["x-api-key"], "synthetic-key-value")
            self.assertEqual(server.headers[1]["x-tenant"], "synthetic-tenant-value")
            self.assertEqual(server.headers[1]["authorization"], TOKEN)
            self.assertEqual(server.headers[1]["content-type"], "application/json")
            self.assertEqual(server.headers[1]["connection"], "close")
            combined = result.stdout + result.stderr + report.read_text(encoding="utf-8")
            for secret in ("synthetic-key-value", "synthetic-tenant-value"):
                self.assertNotIn(secret, combined)

    def test_custom_header_env_never_follows_redirects(self):
        with fixture() as server:
            result = self.invoke(
                server, "--work", "/redirect", "--samples", "1",
                "--header-env", "X-API-Key=TEST_KEY",
                TEST_KEY="synthetic-key-value",
            )
            self.assertEqual(result.returncode, 1)
            self.assertEqual(json.loads(result.stdout)["outcomes"], {"http_302": 1})
            self.assertEqual([r[1] for r in server.sent], ["/ready", "/redirect"])
            self.assertNotIn("x-api-key", server.headers[0])
            self.assertEqual(server.headers[1]["x-api-key"], "synthetic-key-value")
            self.assertNotIn("synthetic-key-value", result.stdout + result.stderr)

    def test_custom_header_env_rejects_invalid_and_reserved_inputs(self):
        with fixture() as server:
            invalid_specs = [
                "X-API-Key",
                "=TEST_KEY",
                "Bad Header=TEST_KEY",
                "X-Test:=TEST_KEY",
                "X-API-Key=1BAD_VAR",
                "X-API-Key=MISSING_VAR",
                "X-API-Key=EMPTY_VAR",
                "X-API-Key=SPACE_VAR",
                "X-API-Key=CRLF_VAR",
                "X-API-Key=DEL_VAR",
                "X-API-Key=LONG_VAR",
            ]
            for spec in invalid_specs:
                with self.subTest(spec=spec):
                    result = self.invoke(
                        server, "--route", "/work", "--header-env", spec,
                        TEST_KEY="ok", EMPTY_VAR="", SPACE_VAR="   ",
                        CRLF_VAR="bad\r\nX-Injected: 1", DEL_VAR="bad\x7fvalue",
                        LONG_VAR="a" * 8193,
                    )
                    self.assertEqual(result.returncode, 2)
                    self.assertNotIn("bad\r\n", result.stdout + result.stderr)
                    self.assertNotIn("X-Injected", result.stdout + result.stderr)

            for reserved in ("Authorization", "Proxy-Authorization", "Cookie", "Host",
                             "Forwarded", "X-Forwarded-For", "X-Forwarded-Host",
                             "X-Forwarded-Proto", "X-Real-IP", "Via",
                             "Content-Length", "Transfer-Encoding", "Connection",
                             "Keep-Alive", "TE", "Trailer", "Upgrade", "Expect"):
                with self.subTest(reserved=reserved):
                    result = self.invoke(
                        server, "--route", "/work",
                        "--header-env", f"{reserved}=TEST_KEY",
                        TEST_KEY="synthetic-secret",
                    )
                    self.assertEqual(result.returncode, 2)
                    self.assertNotIn("synthetic-secret", result.stdout + result.stderr)

            for extra in (
                ("--route", "/work", "--header-env", "X-API-Key=TEST_KEY", "--header-env", "x-api-key=TEST_KEY"),
                ("--route", "/work", "--method", "POST", "--json-env", "DATA", "--header-env", "Content-Type=TEST_KEY"),
                ("--route", "/work", "--baseline-port", "1", "--header-env", "X-API-Key=TEST_KEY"),
            ):
                with self.subTest(extra=extra):
                    result = self.invoke(server, *extra, TEST_KEY="synthetic-secret", DATA=BODY)
                    self.assertEqual(result.returncode, 2)
                    self.assertNotIn("synthetic-secret", result.stdout + result.stderr)

            demo_result = subprocess.run(
                [sys.executable, "-m", "http_release_gate", "--demo", "healthy",
                 "--header-env", "X-API-Key=TEST_KEY"],
                cwd=ROOT, env={**os.environ, "TEST_KEY": "synthetic-secret"},
                capture_output=True, text=True, timeout=10, check=False,
            )
            self.assertEqual(demo_result.returncode, 2)
            self.assertNotIn("synthetic-secret", demo_result.stdout + demo_result.stderr)
            self.assertEqual(server.sent, [])

    def test_request_repr_hides_custom_header_values(self):
        from http_release_gate.request import Request
        req = Request(headers=(("X-API-Key", "synthetic-secret-repr"),))
        self.assertNotIn("synthetic-secret-repr", repr(req))
