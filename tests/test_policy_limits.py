"""Exercise the offline YAML policy loader at its documented limits."""
from pathlib import Path
import tempfile
import unittest

from http_release_gate.suite import load_policy


class PolicyLimitTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name) / "gate.yml"

    @staticmethod
    def endpoint_policy(count):
        routes = [f"/synthetic-fixture-{n}" for n in range(1, count + 1)]
        yaml = "port: 8001\nendpoints:\n" + "".join(
            f"  - route: {route}\n" for route in routes
        )
        return yaml.encode("utf-8"), routes

    def padded_policy(self, size):
        policy, routes = self.endpoint_policy(1)
        # Pad with a valid YAML comment, including a multibyte character.
        # The limit applies to UTF-8 bytes rather than decoded characters.
        prefix = policy + "# café ".encode("utf-8")
        raw = prefix + b"x" * (size - len(prefix) - 1) + b"\n"
        self.assertEqual(len(raw), size)
        return raw, routes[0]

    def test_accepts_twenty_endpoints(self):
        raw, routes = self.endpoint_policy(20)
        self.config.write_bytes(raw)
        port, endpoints = load_policy(self.config)
        self.assertEqual(port, 8001)
        self.assertEqual([endpoint.route for endpoint in endpoints], routes)

    def test_rejects_twenty_one_endpoints_without_echoing_routes(self):
        raw, routes = self.endpoint_policy(21)
        self.config.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "1 to 20 endpoints") as error:
            load_policy(self.config)
        for route in routes:
            self.assertNotIn(route, str(error.exception))

    def test_accepts_exactly_65536_bytes(self):
        raw, route = self.padded_policy(65536)
        self.config.write_bytes(raw)
        port, endpoints = load_policy(self.config)
        self.assertEqual(port, 8001)
        self.assertEqual([endpoint.route for endpoint in endpoints], [route])

    def test_rejects_65537_bytes_without_echoing_fixture_values(self):
        raw, route = self.padded_policy(65537)
        self.config.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "64 KiB maximum") as error:
            load_policy(self.config)
        self.assertNotIn(route, str(error.exception))
        self.assertNotIn("café", str(error.exception))
