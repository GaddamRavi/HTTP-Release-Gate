"""`review guardrails --exceptions`: time-limited exceptions from a trusted file of their own."""

import contextlib
import io
import itertools
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from jsonschema import Draft202012Validator

from http_release_gate import guardrail_exceptions as X
from http_release_gate import review as R

ROOT = Path(__file__).resolve().parents[1]
D = ROOT / "examples" / "policy-review" / "guardrails"
SCHEMA = json.loads((ROOT / "docs/policy-guardrails-v1.schema.json").read_text(encoding="utf-8"))
EXIT = {"COMPLIANT": 0, "EXCEPTED": 0, "VIOLATION": 1, "NOT_COMPARABLE": 2}
BEFORE, AT = "2027-01-31T23:59:59Z", "2027-02-01T00:00:00Z"
KEY = {"require-key": "items"}
LIST = KEY | {"expect-type": "array"}


def entry(check, allow, **other):
    row = {"id": "EX-1", "route": "/", "check": check, "allow": allow, "reason": "A move", "owner": "team", "expires": AT}
    return row | other


class GuardrailExceptionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)

    def run_review(self, *arguments):
        """Exit code, standard output and standard error."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = R.main([str(argument) for argument in arguments])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def check(self, guardrails, policy, exceptions, *options, as_of=BEFORE):
        """The first two are endpoints or the settings of the one endpoint `/`, `exceptions` a list of entries or a text."""
        files = []
        for name, side, rest in (("guardrails", guardrails, {"version": 1}), ("policy", policy, {"port": 1})):
            rows = side if type(side) is list else [{"route": "/"} | side]
            files.append(self.tmp / f"{name}.yml")
            files[-1].write_text(json.dumps(rest | {"endpoints": rows}), encoding="utf-8")
        listed = self.tmp / "exceptions.yml"
        text = exceptions if type(exceptions) is str else json.dumps({"version": 1, "exceptions": exceptions})
        listed.write_text(text, encoding="utf-8")
        clock = [] if as_of is None else ["--as-of", as_of]
        return self.run_review("guardrails", *files, "--exceptions", listed, *clock, *options)

    def report(self, guardrails, policy, exceptions, as_of=BEFORE):
        """The verdict, the state of each exception, and the checks that are not met with the ID that covers each."""
        code, out, err = self.check(guardrails, policy, exceptions, "--format", "json-v1", as_of=as_of)
        self.assertEqual(err, "")
        report = json.loads(out)
        Draft202012Validator(SCHEMA).validate(report)
        self.assertEqual(code, EXIT[report["review"]])
        self.assertIs(report["authorizes_deployment"], False)
        rows = [row for item in report["endpoints"] for row in item["checks"] if row["result"] != "OK"]
        covered = {row["check"]: row["exception"] for row in rows}
        self.assertEqual(report["totals"]["excepted"], sum(name is not None for name in covered.values()))
        self.assertEqual(
            sorted(item["id"] for item in report["exceptions"] if item["state"] == "ACTIVE"),
            sorted(name for name in covered.values() if name is not None),
        )
        return report["review"], {item["id"]: item["state"] for item in report["exceptions"]}, covered

    def assert_state(self, guardrail, policy, exception, state, verdict=None):
        """What becomes of the only exception, and that it covers the check it names when it is active and none otherwise."""
        result, states, covered = self.report(guardrail, policy, [exception])
        self.assertEqual(states, {"EX-1": state})
        self.assertEqual({name for name in covered.values() if name}, {"EX-1"} if state == "ACTIVE" else set())
        if state == "ACTIVE":
            self.assertEqual(covered[exception["check"]], "EX-1")
        self.assertEqual(result, verdict or {"ACTIVE": "EXCEPTED", "UNUSED": "COMPLIANT"}.get(state, "VIOLATION"))

    def test_the_example(self):
        files = [D / name for name in ("guardrails.yml", "gate.yml", "exceptions.yml")]
        with mock.patch("socket.socket", side_effect=AssertionError):
            code, text, _ = self.run_review("guardrails", *files[:2], "--exceptions", files[2], "--as-of", "2027-01-15T00:00:00Z")
        self.assertEqual(code, 1)
        # The documentation shows the file, the first lines and the table of the exceptions.
        document = (ROOT / "docs/policy-review.md").read_text(encoding="utf-8")
        for part in (files[2].read_text(encoding="utf-8"), text.split("\n\nguardrail 2")[0], text[text.index("Exceptions at ") :].split("\n\n")[0]):
            self.assertIn(part, document)

    def test_it_ends_at_the_second_of_its_expiry(self):
        violation = ({"max-p95-ms": 200}, {"max-p95-ms": 300})
        for as_of, verdict, state, covering in (
            ("0001-01-01T00:00:00Z", "EXCEPTED", "ACTIVE", "EX-1"),
            (BEFORE, "EXCEPTED", "ACTIVE", "EX-1"),
            (AT, "VIOLATION", "EXPIRED", None),
            ("2030-01-01T00:00:00Z", "VIOLATION", "EXPIRED", None),
        ):
            with self.subTest(as_of=as_of):
                expected = (verdict, {"EX-1": state}, {"max-p95-ms": covering})
                self.assertEqual(self.report(*violation, [entry("max-p95-ms", 300)], as_of), expected)
                # YAML reads a time without quotes as one.
                text = json.dumps({"version": 1, "exceptions": [entry("max-p95-ms", 300)]}).replace(f'"{AT}"', AT)
                self.assertEqual(self.report(*violation, text, as_of), expected)
        # An expired one is named as such, also when nothing needs it any more.
        self.assertEqual(self.report({"max-p95-ms": 200}, {"max-p95-ms": 200}, [entry("max-p95-ms", 300)], AT)[:2], ("COMPLIANT", {"EX-1": "EXPIRED"}))

    def test_the_clock_of_the_machine(self):
        now = datetime.now(timezone.utc)
        for hours, state in ((1, "ACTIVE"), (-1, "EXPIRED")):
            expires = X.stamp(now + timedelta(hours=hours))
            arguments = ({"max-p95-ms": 200}, {"max-p95-ms": 300}, [entry("max-p95-ms", 300, expires=expires)])
            self.assertEqual(self.report(*arguments, None)[1], {"EX-1": state})
            report = json.loads(self.check(*arguments, "--format", "json-v1", as_of=None)[1])
            self.assertEqual(report["clock"], "SYSTEM")
            self.assertLess(abs(X.moment(report["evaluated_at"]) - now), timedelta(minutes=5))
        report = json.loads(self.check(*arguments, "--format", "json-v1")[1])
        self.assertEqual((report["clock"], report["evaluated_at"]), ("AS_OF", BEFORE))

    def test_how_far_an_exception_reaches(self):
        header = {"require-header": "X-Version"}
        media = {"expect-content-type": "application/json"}
        for guardrail, policy, check, allow, state in (
            ({"max-p95-ms": 200}, {"max-p95-ms": 299}, "max-p95-ms", 300, "ACTIVE"),
            ({"max-p95-ms": 200}, {"max-p95-ms": 300}, "max-p95-ms", 300, "ACTIVE"),
            ({"max-p95-ms": 200}, {"max-p95-ms": 301}, "max-p95-ms", 300, "MISMATCHED"),
            ({"max-p95-ms": 200}, {}, "max-p95-ms", 300, "MISMATCHED"),
            ({"max-p95-ms": 200}, {}, "max-p95-ms", None, "ACTIVE"),
            ({"max-p95-ms": 200}, {"max-p95-ms": 9000}, "max-p95-ms", None, "ACTIVE"),
            ({"max-p95-ms": 200}, {"max-p95-ms": 200}, "max-p95-ms", 300, "UNUSED"),
            # One that permits no more than the guardrail does covers nothing.
            ({"max-p95-ms": 200}, {"max-p95-ms": 201}, "max-p95-ms", 100, "MISMATCHED"),
            ({"max-error-pct": 1}, {"min-pct": 95}, "error-budget", 5, "ACTIVE"),
            ({"max-error-pct": 1}, {}, "error-budget", 5, "ACTIVE"),  # A live check lets 5% fail by default.
            ({"max-error-pct": 1}, {}, "error-budget", 4.99, "MISMATCHED"),
            ({"expect-status": 200}, {"expect-status": [200, 503]}, "expect-status", [503, 200], "ACTIVE"),
            ({"expect-status": 200}, {"expect-status": 503}, "expect-status", [503, 200], "ACTIVE"),
            ({"expect-status": 200}, {"expect-status": [200, 404]}, "expect-status", [503, 200], "MISMATCHED"),
            (LIST | {"min-items": 5}, LIST | {"min-items": 1}, "min-items", 1, "ACTIVE"),
            (LIST | {"min-items": 5}, LIST | {"min-items": 0}, "min-items", 1, "MISMATCHED"),
            (LIST, KEY, "expect-type", None, "ACTIVE"),
            (LIST, KEY | {"expect-type": "string"}, "expect-type", "string", "ACTIVE"),
            (LIST, KEY | {"expect-type": "object"}, "expect-type", "string", "MISMATCHED"),
            (KEY, {}, "require-key", None, "ACTIVE"),
            (KEY, {}, "require-key", "items", "MISMATCHED"),
            (KEY | {"expect-json": "1"}, KEY | {"expect-json": "2"}, "expect-json", "2", "ACTIVE"),
            (KEY | {"expect-json": "1"}, KEY | {"expect-json": "2.0"}, "expect-json", "2", "MISMATCHED"),
            (header, {"require-header": "x-other"}, "require-header", "X-Other", "ACTIVE"),
            (media, {"expect-content-type": "text/html"}, "expect-content-type", "text/plain", "MISMATCHED"),
            # No guardrail asks for this check.
            ({"max-p95-ms": 200}, {"max-p95-ms": 300}, "max-p99-ms", 300, "MISMATCHED"),
        ):
            with self.subTest(guardrail=guardrail, policy=policy, allow=allow):
                self.assert_state(guardrail, policy, entry(check, allow), state)

    def test_one_exception_covers_one_check_of_one_route(self):
        limits = {"max-p95-ms": 200, "max-p99-ms": 400}
        guardrails = [{"route": "/a"} | limits, {"route": "/a?page=1"} | limits]
        policy = [{"route": "/a?page=1", "max-p95-ms": 300, "max-p99-ms": 400}, {"route": "/a", "max-p95-ms": 300, "max-p99-ms": 500}]
        exceptions = [entry(check, 500, id=f"{check}{route}".replace("/", "-").replace("?page=", "-"), route=route) for check in limits for route in ("/a", "/a?page=1")]
        for count in range(len(exceptions) + 1):
            for chosen in itertools.combinations(exceptions, count):
                with self.subTest(chosen=[item["id"] for item in chosen]):
                    code, out, _ = self.check(guardrails, policy, list(chosen), "--format", "json-v1")
                    report = json.loads(out)
                    scopes = {(item["route"], item["check"]) for item in chosen}
                    needed = {("/a", "max-p95-ms"), ("/a", "max-p99-ms"), ("/a?page=1", "max-p95-ms")}
                    self.assertEqual(code, int(not needed <= scopes))
                    self.assertEqual(report["totals"]["excepted"], len(needed & scopes))
                    for item, listed in zip(chosen, report["exceptions"]):
                        self.assertEqual(listed["state"], "ACTIVE" if (item["route"], item["check"]) in needed else "UNUSED")
                        self.assertEqual(listed["guardrail"], 1 if item["route"] == "/a" else 2)

    def test_a_missing_endpoint(self):
        guardrail = [{"route": "/"}, {"route": "/b", "max-p95-ms": 200}]
        for exception, state, verdict in (
            (entry("endpoint", None, route="/b"), "ACTIVE", "EXCEPTED"),
            (entry("endpoint", None, route="/c"), "MISMATCHED", "VIOLATION"),
            (entry("max-p95-ms", None, route="/b"), "MISMATCHED", "VIOLATION"),
            (entry("endpoint", None), "UNUSED", "VIOLATION"),
        ):
            with self.subTest(exception=exception):
                self.assert_state(guardrail, {}, exception, state, verdict)

    def test_what_cannot_be_compared_is_never_covered(self):
        for guardrail, policy, check, allow in (
            (KEY, {"require-key": "other"}, "require-key", "other"),
            (KEY, {"require-key": "other"}, "require-key", None),
            (LIST, KEY | {"min-items": 1}, "expect-type", None),
        ):
            with self.subTest(guardrail=guardrail, policy=policy):
                self.assert_state(guardrail, policy, entry(check, allow), "MISMATCHED", "NOT_COMPARABLE")
        guardrail, policy = KEY | {"max-p95-ms": 200}, {"require-key": "other", "max-p95-ms": 300}
        self.assert_state(guardrail, policy, entry("max-p95-ms", 300), "ACTIVE", "NOT_COMPARABLE")

    def test_an_invalid_entry_is_named_by_its_position(self):
        good = entry("max-p95-ms", 300)
        for bad in (
            {},
            [],
            "EX-1",
            {name: value for name, value in good.items() if name != "owner"},
            good | {"note": "x"},
            good | {"id": "EX 1"},
            good | {"id": "*"},
            good | {"id": 1},
            good | {"owner": "a|b"},
            good | {"owner": ""},
            good | {"reason": " "},
            good | {"reason": "x" * 201},
            good | {"route": "*"},
            good | {"route": ["/"]},
            good | {"route": "https://example.invalid/"},
            good | {"check": "*"},
            good | {"check": ["max-p95-ms"]},
            good | {"check": "samples", "allow": 1},
            good | {"check": "timeout-ms", "allow": 1},
            good | {"check": "route", "allow": "/"},
            good | {"check": "endpoint", "allow": "present"},
            good | {"allow": "300"},
            good | {"allow": 0},
            good | {"check": "expect-status", "allow": None},
            good | {"check": "error-budget", "allow": None},
            good | {"check": "error-budget", "allow": 101},
            good | {"expires": None},
            good | {"expires": 1801440000},
            good | {"expires": ""},
            good | {"expires": "never"},
            good | {"expires": "2027-02-01"},
            good | {"expires": "2027-02-01T00:00:00"},
            good | {"expires": "2027-02-01T00:00:00+01:00"},
            good | {"expires": "2027-02-30T00:00:00Z"},
            good | {"expires": "2027-02-01T24:00:00Z"},
            good | {"route": "/b"},  # The ID of the first entry.
            good | {"id": "EX-2"},  # The check of the first entry.
        ):
            with self.subTest(bad=bad):
                code, out, err = self.check({"max-p95-ms": 200}, {"max-p95-ms": 300}, [good, bad])
                self.assertEqual((code, out), (2, ""))
                self.assertIn("exception 2 is invalid", err)
                self.assertIn("nothing was compared", err)

    def test_an_invalid_time_without_quotes(self):
        text = json.dumps({"version": 1, "exceptions": [entry("max-p95-ms", 300)]})
        for time in ("2027-02-01", "2027-02-01T00:00:00", "2027-02-01T00:00:00+01:00", "2027-02-01T00:00:00.5Z", "2027-02-30T00:00:00Z"):
            with self.subTest(time=time):
                code, out, err = self.check({"max-p95-ms": 200}, {"max-p95-ms": 300}, text.replace(f'"{AT}"', time))
                self.assertEqual((code, out), (2, ""))
                self.assertIn("nothing was compared", err)

    def test_an_invalid_file(self):
        many = [entry("max-p95-ms", 300, id=f"EX-{i}", route=f"/{i}") for i in range(101)]
        self.assertEqual(self.check({}, {}, many[:100])[0], 0)
        self.assertEqual(self.check({}, {}, [])[0], 0)
        for text in (
            many,
            "",
            "[]",
            "version: 1\n",
            "version: 2\nexceptions: []\n",
            "version: true\nexceptions: []\n",
            "version: 1\nexceptions: {}\n",
            "version: 1\nexceptions: []\nexceptions: []\n",
            "version: 1\nexceptions: &a []\n",
            "version: 1\nexceptions: []\n#" + "x" * 65536,
        ):
            with self.subTest(text=str(text)[:60]):
                code, out, err = self.check({}, {}, text)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("the exception file is invalid", err)
        code, _, err = self.run_review("guardrails", D / "guardrails.yml", D / "gate.yml", "--exceptions", self.tmp / "nothing.yml")
        self.assertEqual(code, 2)
        self.assertIn("the exception file is invalid", err)

    def test_options(self):
        files = (D / "guardrails.yml", D / "gate.yml")
        listed = ("--exceptions", D / "exceptions.yml")
        for arguments in (
            ("guardrails", *files, "--as-of", AT),
            ("guardrails", *files, *listed, "--as-of", "2027-02-01"),
            ("guardrails", *files, *listed, "--as-of", "now"),
            ("guardrails", *files, *listed, "--as-of", ""),
            ("gate", files[1], files[1], *listed),
            ("environments", f"a={files[1]}", f"b={files[1]}", *listed),
            ("environments", f"a={files[1]}", f"b={files[1]}", "--as-of", AT),
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.run_review(*arguments)[:2], (2, ""))

    def test_the_file_changes_no_finding(self):
        """The same checks with the same results and advice, with exceptions or without."""
        files = (D / "guardrails.yml", D / "gate.yml", "--format", "json-v1")
        plain, covered = (json.loads(self.run_review("guardrails", *files, *more)[1]) for more in ((), ("--exceptions", D / "exceptions.yml", "--as-of", BEFORE)))
        self.assertEqual((plain["exceptions"], plain["evaluated_at"], plain["clock"]), ([], None, None))
        rows = [[{**row, "exception": None} for item in report["endpoints"] for row in item["checks"]] for report in (plain, covered)]
        self.assertEqual(*rows)
        self.assertEqual({**covered["totals"], "excepted": 0}, plain["totals"])

    def test_no_private_value_is_shown(self):
        exception = entry("require-key", None, route="/CANARY1?token=CANARY2", reason="CANARY3")
        guardrail, policy = {"route": exception["route"], "require-key": "CANARY4"}, {"route": exception["route"]}
        cases = [[exception], [exception | {"route": "/CANARY5"}], [exception | {"allow": "CANARY6"}], [exception | {"CANARY7": 1}], "CANARY8: ["]
        for exceptions, options in itertools.product(cases, ((), ("--markdown",), ("--format", "json-v1"))):
            with self.subTest(exceptions=exceptions, options=options):
                _, out, err = self.check([guardrail], [policy], exceptions, *options)
                self.assertNotIn("canary", (out + err).lower())

    def test_the_summary(self):
        page = self.check({"max-p95-ms": 200}, {"max-p95-ms": 300}, [entry("max-p95-ms", 300)], "--markdown")[1]
        self.assertIn("### Policy guardrails: excepted\n", page)
        self.assertIn("| 1 | `max-p95-ms` | looser, excepted (EX-1) | 200 | 300 | Set `max-p95-ms` to at most 200. |\n", page)
        self.assertIn(f"\nExceptions at {BEFORE}, as asked for:\n", page)
        self.assertIn(f"| EX-1 | active | 1 | max-p95-ms | team | {AT} |\n", page)
        self.assertIn(X.DECLARED, page)
        self.assertNotIn(X.DECLARED, self.check({}, {}, [], "--markdown")[1])

    def test_the_ones_in_use_come_first(self):
        listed = [entry("max-p99-ms", 1, id="b"), entry("max-p95-ms", 300, id="a")]
        out = self.check({"max-p95-ms": 200}, {"max-p95-ms": 300}, listed)[1]
        self.assertLess(out.index("\n  a "), out.index("\n  b "))


if __name__ == "__main__":
    unittest.main()
