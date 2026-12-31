"""`review guardrails`: a native policy against minimum requirements from a trusted file."""

import contextlib
import io
import itertools
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jsonschema import Draft202012Validator

from http_release_gate import guardrails as G
from http_release_gate import review as R
from http_release_gate import suite
from http_release_gate.environments import CHECKS

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review" / "guardrails"
SCHEMA = json.loads((ROOT / "docs/policy-guardrails-v1.schema.json").read_text(encoding="utf-8"))
EXIT = {"COMPLIANT": 0, "VIOLATION": 1, "NOT_COMPARABLE": 2}
KEY = {"require-key": "items"}
LIST = KEY | {"expect-type": "array"}


class PolicyGuardrailTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def file(self, name, content):
        if isinstance(content, Path):
            return content
        path = self.tmp / f"{name}.yml"
        path.write_text(content if type(content) is str else json.dumps(content), encoding="utf-8")
        return path

    def run_review(self, *arguments):
        """Exit code, standard output and standard error."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = R.main([str(argument) for argument in arguments])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def check(self, guardrails, policy, *options):
        """Each side is a file, a text, a whole document, a list of endpoints or the settings of the one endpoint `/`."""
        files = []
        for name, side, rest in (("guardrails", guardrails, {"version": 1}), ("policy", policy, {"port": 1})):
            if type(side) is dict and "endpoints" not in side:
                side = [{"route": "/"} | side]
            files.append(self.file(name, rest | {"endpoints": side} if type(side) is list else side))
        return self.run_review("guardrails", *files, *options)

    def report(self, guardrails, policy):
        """The verdict, and the result of each check by guardrail and name."""
        code, out, _ = self.check(guardrails, policy, "--format", "json-v1")
        report = json.loads(out)
        Draft202012Validator(SCHEMA).validate(report)
        self.assertEqual(code, EXIT[report["review"]])
        rows = {(e["guardrail"], row["check"]): row for e in report["endpoints"] for row in e["checks"]}
        self.assertEqual(report["totals"].pop("checks"), len(rows))
        self.assertEqual(sum(report["totals"].values()), len(rows))
        self.assertTrue(all((row["advice"] is None) == (row["result"] == "OK") for row in rows.values()))
        return report["review"], {key: row["result"] for key, row in rows.items()}

    def assert_result(self, guardrail, policy, check, result):
        """`result` for this check, every other one met, and the exit code that follows."""
        verdict, rows = self.report(guardrail, policy)
        self.assertEqual({key: value for key, value in rows.items() if value != "OK"}, {} if result == "OK" else {(1, check): result})
        self.assertEqual(verdict, {"OK": "COMPLIANT", "NOT_COMPARABLE": "NOT_COMPARABLE"}.get(result, "VIOLATION"))

    def test_the_example(self):
        with mock.patch("socket.socket", side_effect=AssertionError):
            code, text, _ = self.check(D / "guardrails.yml", D / "gate.yml")
        self.assertEqual(code, 1)
        # The documentation shows both files and this output.
        document = (ROOT / "docs/policy-review.md").read_text(encoding="utf-8")
        for part in (text.removesuffix(f"{G.LIMITS}\n"), *((D / name).read_text(encoding="utf-8") for name in ("guardrails.yml", "gate.yml"))):
            self.assertIn(part, document)

    def test_the_error_budget(self):
        for policy, result in (
            ({"max-error-pct": 1}, "OK"),
            ({"max-error-pct": "1.00"}, "OK"),
            ({"max-error-pct": 0.5}, "OK"),
            ({"min-pct": 99}, "OK"),
            ({"min-pct": 98}, "LOOSER"),
            ({"max-error-pct": 1.01}, "LOOSER"),
            ({"max-error-pct": 5}, "LOOSER"),
            ({}, "LOOSER"),  # A live check lets 5% fail when the policy says nothing.
        ):
            for guardrail in ({"max-error-pct": 1}, {"min-pct": 99}):
                with self.subTest(policy=policy, guardrail=guardrail):
                    self.assert_result(guardrail, policy, "error-budget", result)

    def test_one_percentile_never_makes_up_for_the_other(self):
        both = {"max-p95-ms": 200, "max-p99-ms": 400}
        for policy, check, result in (
            (both, None, "OK"),
            ({"max-p95-ms": 150}, "max-p99-ms", "MISSING"),
            ({"max-p99-ms": 100}, "max-p95-ms", "MISSING"),
            ({"max-p95-ms": 150, "max-p99-ms": 401}, "max-p99-ms", "LOOSER"),
            ({"max-p95-ms": 201, "max-p99-ms": 400}, "max-p95-ms", "LOOSER"),
        ):
            with self.subTest(policy=policy):
                self.assert_result(both, policy, check, result)

    def test_response_checks(self):
        scalar = KEY | {"expect-json": "1"}
        for guardrail, policy, check, result in (
            # A live check accepts only 200 when the policy says nothing.
            ({"expect-status": 200}, {}, "expect-status", "OK"),
            ({"expect-status": 200}, {"expect-status": [200, 201]}, "expect-status", "LOOSER"),
            ({"expect-status": [200, 204]}, {"expect-status": [204]}, "expect-status", "OK"),
            ({"expect-status": [200, 204]}, {"expect-status": [204, 200, 204]}, "expect-status", "OK"),
            ({"expect-status": [200, 204]}, {"expect-status": [204, 404]}, "expect-status", "DIFFERENT"),
            ({"expect-status": 200}, {"expect-status": 503}, "expect-status", "DIFFERENT"),
            (KEY, {}, "require-key", "MISSING"),
            (KEY, {"require-key": "other"}, "require-key", "NOT_COMPARABLE"),
            (LIST, KEY, "expect-type", "MISSING"),
            (LIST, KEY | {"expect-type": "string"}, "expect-type", "DIFFERENT"),
            (KEY | {"expect-type": "number"}, KEY | {"expect-type": "integer"}, "expect-type", "OK"),
            (KEY | {"expect-type": "integer"}, KEY | {"expect-type": "number"}, "expect-type", "LOOSER"),
            # These ask for a list or a number too, in another way.
            (LIST, KEY | {"min-items": 1}, "expect-type", "NOT_COMPARABLE"),
            (KEY | {"expect-type": "number"}, scalar, "expect-type", "NOT_COMPARABLE"),
            (LIST | {"min-items": 1}, LIST, "min-items", "MISSING"),
            (LIST | {"min-items": 1}, LIST | {"min-items": 0}, "min-items", "LOOSER"),
            (LIST | {"min-items": 1}, LIST | {"min-items": 2}, "min-items", "OK"),
            (LIST | {"max-items": 5}, LIST | {"max-items": 6}, "max-items", "LOOSER"),
            (LIST | {"max-items": 5}, LIST | {"max-items": 5}, "max-items", "OK"),
            (scalar, scalar, "expect-json", "OK"),
            (scalar, KEY | {"expect-type": "integer"}, "expect-json", "MISSING"),
            (scalar, KEY | {"expect-json": "1.0"}, "expect-json", "DIFFERENT"),
            (scalar, KEY | {"expect-json": "true"}, "expect-json", "DIFFERENT"),
            (KEY | {"expect-json": "null"}, KEY, "expect-json", "MISSING"),
            ({"expect-content-type": "application/json"}, {"expect-content-type": "Application/JSON"}, "expect-content-type", "OK"),
            ({"expect-content-type": "application/json"}, {"expect-content-type": "text/html"}, "expect-content-type", "DIFFERENT"),
            ({"expect-content-type": "application/json"}, {}, "expect-content-type", "MISSING"),
            ({"require-header": "X-Version"}, {"require-header": "x-version"}, "require-header", "OK"),
            ({"require-header": "X-Version"}, {"require-header": "X-Other"}, "require-header", "DIFFERENT"),
            ({"require-header": "X-Version"}, {"expect-content-type": "a/b"}, "require-header", "MISSING"),
            ({"require-header": "Content-Type"}, {"expect-content-type": "a/b"}, "require-header", "NOT_COMPARABLE"),
        ):
            with self.subTest(guardrail=guardrail, policy=policy):
                self.assert_result(guardrail, policy, check, result)

    def test_another_key_makes_what_is_said_about_it_incomparable(self):
        guardrail = LIST | {"min-items": 1, "max-items": 5}
        verdict, rows = self.report(guardrail, guardrail | {"require-key": "other"})
        self.assertEqual(verdict, "NOT_COMPARABLE")
        self.assertEqual({rows.pop((1, "endpoint"))}, {"OK"})
        self.assertEqual(set(rows.values()), {"NOT_COMPARABLE"})

    def test_what_cannot_be_compared_goes_before_a_violation(self):
        verdict, rows = self.report({"max-error-pct": 1} | KEY, {"max-error-pct": 5, "require-key": "other"})
        self.assertEqual((verdict, rows[1, "error-budget"], rows[1, "require-key"]), ("NOT_COMPARABLE", "LOOSER", "NOT_COMPARABLE"))
        code, out, err = self.check({"max-error-pct": 1}, {"max-error-pct": 5, "expect-json": "1"})
        self.assertEqual((code, out), (2, ""))
        self.assertIn("nothing was compared", err)

    def test_routes(self):
        trusted = [{"route": "/a?page=1", "max-p95-ms": 100}, {"route": "/b", "max-p95-ms": 200}]
        policy = [{"route": "/c"}, {"name": "x", "route": "/b", "max-p95-ms": 200}, {"route": "/a?page=1", "max-p95-ms": 100}]
        for order in itertools.permutations(policy):
            verdict, rows = self.report(trusted, list(order))
            self.assertEqual((verdict, set(rows.values()), len(rows)), ("COMPLIANT", {"OK"}, 4))
        self.assertEqual(self.report(trusted[::-1], policy)[0], "COMPLIANT")
        for left in (policy[:2], [*policy[:2], {"route": "/a", "max-p95-ms": 1}], [*policy[:2], {"route": "/a?page=2", "max-p95-ms": 1}]):
            verdict, rows = self.report(trusted, left)
            self.assertEqual((verdict, rows), ("VIOLATION", {(1, "endpoint"): "MISSING", (2, "endpoint"): "OK", (2, "max-p95-ms"): "OK"}))
        # The port is not part of a guardrail, and neither is an endpoint that has none.
        report = json.loads(self.check(trusted, {"port": 9, "endpoints": policy}, "--format", "json-v1")[1])
        self.assertEqual((report["review"], report["without_guardrail"]), ("COMPLIANT", 1))
        self.assertEqual([entry["policy"] for entry in report["endpoints"]], [3, 2])

    def test_a_guardrail_only_says_what_it_writes_down(self):
        self.assertEqual(self.report({}, {"min-pct": 1, "expect-status": 500}), ("COMPLIANT", {(1, "endpoint"): "OK"}))

    def test_invalid_input(self):
        good, twice = {"max-p95-ms": 1}, [{"route": "/", "name": "a"}, {"route": "/", "name": "b"}]
        self.assertEqual(self.check(good, good)[0], 0)
        for guardrails, policy in (
            ([], good),
            ([{"route": f"/{i}"} for i in range(21)], good),
            ([{"route": "/"}, {"route": "/"}], good),
            ({"version": 2, "endpoints": [{"route": "/"}]}, good),
            ({"version": True, "endpoints": [{"route": "/"}]}, good),
            ({"endpoints": [{"route": "/"}]}, good),
            ({"version": 1, "port": 1, "endpoints": [{"route": "/"}]}, good),
            ({"max-p95-ms": 0}, good),
            ({"min-items": 1}, good),
            ({"min-pct": 99, "max-error-pct": 1}, good),
            ({"max-p95": 1}, good),
            ({"samples": 20}, good),
            ({"timeout-ms": 20}, good),
            ({"name": "a"}, good),
            ("version: 1\nendpoints:\n  - route: /\n    max-p95-ms: 1\n    max-p95-ms: 9\n", good),
            ("version: 1\nendpoints: &a\n  - route: /\n", good),
            ("version: 1\nendpoints:\n  - route: /\n#" + "x" * 65536, good),
            ("", good),
            (self.tmp / "nothing.yml", good),
            (good, twice),
            (good, {"max-p95-ms": "1"}),
            (good, {"expect-json": "1"}),
            (good, []),
            (good, ""),
            (good, self.tmp / "nothing.yml"),
        ):
            with self.subTest(guardrails=str(guardrails)[:80], policy=policy):
                code, out, err = self.check(guardrails, policy)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("nothing was compared", err)
        # The two files in the wrong order are never a pass.
        self.assertEqual(self.run_review("guardrails", D / "gate.yml", D / "guardrails.yml")[:2], (2, ""))

    def test_options_of_other_modes_are_refused(self):
        files = [self.file("g", {"version": 1, "endpoints": [{"route": "/"}]}), self.file("p", {"port": 1, "endpoints": [{"route": "/"}]})]
        self.assertEqual(self.run_review("guardrails", *files)[0], 0)
        for arguments in (files[:1], [*files, files[1]], [*files, "--json"], [*files, "--count", "1"], [*files, "--evidence", "x"]):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_review("guardrails", *arguments)[:2], (2, ""))

    def test_every_setting_is_a_guardrail_or_refused_on_purpose(self):
        self.assertEqual(suite._FIELDS - G.FIELDS, {"name", "samples", "timeout-ms"})
        self.assertLessEqual(set(G.REQUIRED), set(CHECKS))

    def test_no_private_value_is_shown(self):
        secret = {
            "route": "/CANARY1?token=CANARY2",
            "require-key": "CANARY3",
            "expect-json": '"CANARY4"',
            "expect-content-type": "canary5/x",
            "require-header": "CANARY6",
        }
        other = secret | {"expect-json": '"CANARY7"', "expect-content-type": "canary8/x", "require-header": "CANARY9"}
        broken = "port: 1\nendpoints:\n  - route: /CANARY1?token=CANARY2\n    CANARY3: [\n"
        cases = (([secret], [secret]), ([secret], [other]), ([secret], [other | {"require-key": "CANARY10"}]), ([secret], [{"route": "/CANARY11"}]))
        cases += (([secret], broken), (broken, [secret]), ([secret | {"CANARY12": 1}], [secret]), ([secret], [secret | {"CANARY12": 1}]))
        for (guardrails, policy), options in itertools.product(cases, ((), ("--markdown",), ("--format", "json-v1"))):
            with self.subTest(guardrails=guardrails, policy=policy, options=options):
                _, out, err = self.check(guardrails, policy, *options)
                self.assertNotIn("canary", (out + err).lower())

    def test_the_summary(self):
        code, page, _ = self.check(D / "guardrails.yml", D / "gate.yml", "--markdown")
        self.assertEqual(code, 1)
        self.assertIn("### Policy guardrails: violation\n", page)
        self.assertIn("| 1 | `max-p99-ms` | missing | 400 | absent | Set `max-p99-ms` to at most 400. |\n", page)
        self.assertNotIn("max-p95-ms", page)
        page = self.check(KEY, {"require-key": "other"}, "--markdown")[1]
        self.assertIn("### Policy guardrails: not comparable\n", page)
        page = self.check({}, {}, "--markdown")[1]
        self.assertIn("### Policy guardrails: compliant\n", page)
        self.assertNotIn("|", page)


if __name__ == "__main__":
    unittest.main()
