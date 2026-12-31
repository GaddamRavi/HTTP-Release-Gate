"""Hold a native policy to minimum requirements from a trusted file. Nothing is requested or measured."""

from datetime import datetime, timezone

from http_release_gate.environments import CHECKS, ON_A_KEY, SHOWN, effective, shown, weakened
from http_release_gate.guardrail_exceptions import DECLARED, STATES, apply, read_exceptions, stamp
from http_release_gate.report import markdown_table
from http_release_gate.review import code, require

# `samples` and `timeout-ms` say how a check measures, not how good a release has to be.
REQUIRED = [check for check in CHECKS if check not in ("route", "samples", "timeout-ms")]
FIELDS = {"route"}.union(*(CHECKS[check] for check in REQUIRED))
VIOLATIONS = ("MISSING", "LOOSER", "DIFFERENT")
RESULTS = ("OK", *VIOLATIONS, "NOT_COMPARABLE")
LIMITS = "This compares two files. Nothing was measured, and a compliant policy approves no deployment."


def read_guardrails(path):
    """For each endpoint its route and the value of each check that the file writes down."""
    from http_release_gate.suite import parse_endpoint, read_yaml

    data = read_yaml(str(path))
    require(type(data) is dict and set(data) == {"version", "endpoints"})
    require(type(data["version"]) is int and data["version"] == 1)
    require(type(data["endpoints"]) is list and 1 <= len(data["endpoints"]) <= 20)
    guardrails = {}
    for row in data["endpoints"]:
        require(type(row) is dict and set(row) <= FIELDS)
        values = effective(parse_endpoint(row, 1))
        require(values["route"] not in guardrails)
        guardrails[values["route"]] = {check: values[check] for check in REQUIRED if CHECKS[check] & set(row)}
    return guardrails


def read_policy(path):
    """What a live check applies at each route, with the position of the endpoint in the file."""
    from http_release_gate.suite import load_policy

    policy = {}
    for position, endpoint in enumerate(load_policy(str(path))[1], 1):
        require(endpoint.route not in policy)
        policy[endpoint.route] = position, effective(endpoint)
    return policy


def implied(check, required, configured):
    """Another check of the policy may ask for the same as this absent one. That is not worked out, so nothing is said."""
    if check == "expect-type":
        return any(configured[name] is not None for name in ("min-items", "max-items", "expect-json"))
    return check == "require-header" and required[check] == "content-type" and configured["expect-content-type"] is not None


def judge(check, row, required, configured):
    """The result of one check that `weakened` lists."""
    if row["result"] == "REMOVED":
        return "NOT_COMPARABLE" if implied(check, required, configured) else "MISSING"
    if row["result"] == "LOOSER":
        return "LOOSER"
    other_key = check in {*ON_A_KEY, "require-key"} and required["require-key"] != configured["require-key"]
    return "NOT_COMPARABLE" if other_key else "DIFFERENT"


def advice(check, result, value):
    """What to change in the policy. A value that can be private is not repeated."""
    setting = f"`{check}`"
    if result == "OK":
        return None
    if check == "endpoint":
        return "Add an endpoint with exactly the route of this guardrail."
    if check == "error-budget":
        return f"Allow at most {value}% of failures, with `max-error-pct` or `min-pct`."
    if check == "expect-status":
        return f"Allow only {', '.join(map(str, value))} in {setting}."
    if check in SHOWN:
        return f"Set {setting} to {'at least' if check == 'min-items' else 'at most'} {value}."
    if result == "NOT_COMPARABLE":
        return f"Use the {setting} of this guardrail. What the policy has cannot be compared with it."
    return f"Use the {setting} of this guardrail."


def line(check, result, required, configured):
    values = {"required": shown(check, required), "configured": shown(check, configured), "present": configured is not None}
    return {"check": check, "result": result, **values, "advice": advice(check, result, values["required"]), "exception": None}


def compare(guardrails, policy, exceptions=None, as_of=None):
    """`as_of` is a UTC time that stands for the clock of the machine when it is asked whether an exception has expired."""
    trusted, proposed = read_guardrails(guardrails), read_policy(policy)
    entries = [] if exceptions is None else read_exceptions(exceptions, ("endpoint", *REQUIRED))
    now = datetime.now(timezone.utc) if as_of is None else as_of
    endpoints, judged = [], {}
    for number, (route, checks) in enumerate(trusted.items(), 1):
        position, configured = proposed.get(route, (None, None))
        rows = [line("endpoint", "MISSING" if configured is None else "OK", None, configured)]
        if configured is not None:
            required = dict.fromkeys(CHECKS) | checks
            weak = {row["check"]: row for row in weakened(required, configured)}
            for check, value in checks.items():
                result = judge(check, weak[check], required, configured) if check in weak else "OK"
                rows.append(line(check, result, value, configured[check]))
        endpoints.append({"guardrail": number, "policy": position, "checks": rows})
        judged |= {(route, row["check"]): row for row in rows}
    positions = {route: number for number, route in enumerate(trusted, 1)}
    listed = apply(entries, now, positions, judged, {route: values for route, (_, values) in proposed.items()}, VIOLATIONS)
    results = [row["result"] for row in judged.values()]
    totals = {result.lower(): results.count(result) for result in RESULTS}
    excepted = sum(row["exception"] is not None for row in judged.values())
    violated = sum(result in VIOLATIONS for result in results) > excepted
    verdict = "VIOLATION" if violated else "EXCEPTED" if excepted else "COMPLIANT"
    return {
        "schema_version": 1,
        "review": "NOT_COMPARABLE" if totals["not_comparable"] else verdict,
        "authorizes_deployment": False,
        "totals": {"checks": len(results)} | totals | {"excepted": excepted},
        "endpoints": endpoints,
        "without_guardrail": len(proposed.keys() - trusted.keys()),
        "evaluated_at": None if exceptions is None else stamp(now),
        "clock": None if exceptions is None else "SYSTEM" if as_of is None else "AS_OF",
        "exceptions": listed,
    }


def counted(result):
    totals = result["totals"]
    return (
        f"{totals['checks']} checks at {len(result['endpoints'])} endpoints: {totals['ok']} ok, "
        f"{totals['missing']} missing, {totals['looser']} looser, {totals['different']} different, "
        f"{totals['not_comparable']} not comparable"
    ) + (f" | {totals['excepted']} covered by an exception" if totals["excepted"] else "")


def cells(row):
    """The result, the required and the configured value."""

    def text(value):
        if value is None:
            return "present" if row["check"] == "endpoint" else "not shown"
        if row["check"] == "expect-status":
            return ", ".join(map(str, value))
        return f"{value}%" if row["check"] == "error-budget" else str(value)

    configured = text(row["configured"]) if row["present"] else "absent"
    noted = f", excepted ({row['exception']})" if row["exception"] else ""
    return [row["result"].lower().replace("_", " ") + noted, text(row["required"]), configured]


def notes(result):
    """What was left out, and what the exceptions are worth."""
    count = result["without_guardrail"]
    left_out = [f"Endpoints of the policy without a guardrail: {count}. Nothing was checked there."] if count else []
    return left_out + ([DECLARED] if result["exceptions"] else [])


def exception_rows(result):
    """The exceptions as a table, with the ones that cover something first."""
    columns = ["exception", "state", "guardrail", "check", "owner", "expires"]
    order = sorted(result["exceptions"], key=lambda entry: STATES.index(entry["state"]))
    return columns, [
        [entry["id"], entry["state"].lower(), str(entry["guardrail"] or "none"), *(entry[name] for name in columns[3:])]
        for entry in order
    ]


def judged_at(result):
    return f"Exceptions at {result['evaluated_at']}, {'the clock of this machine' if result['clock'] == 'SYSTEM' else 'as asked for'}"


def aligned(table):
    widths = [max(map(len, column)) for column in zip(*table)]
    return ["  " + "  ".join(text.ljust(width) for text, width in zip(row, widths)).rstrip() for row in table]


def show_guardrails(result):
    print(f"{result['review']} | {counted(result)}")
    for entry in result["endpoints"]:
        table = [["check", "result", "required", "configured"], *([row["check"], *cells(row)] for row in entry["checks"])]
        where = "" if entry["policy"] is None else f", endpoint {entry['policy']} of the policy"
        print(f"\nguardrail {entry['guardrail']}{where}")
        print("\n".join(aligned(table)))
        for row in entry["checks"]:
            if row["advice"]:
                print(f"  -> {row['check']}: {row['advice']}")
    if result["exceptions"]:
        columns, rows = exception_rows(result)
        print(f"\n{judged_at(result)}")
        print("\n".join(aligned([columns, *rows])))
    print()
    for text in [*notes(result), LIMITS]:
        print(text)


def markdown_guardrails(result):
    """A summary for a CI job page, with a row for each check that is not met."""
    parts = [f"### Policy guardrails: {result['review'].replace('_', ' ').lower()}", f"{counted(result)}."]
    rows = [
        [str(entry["guardrail"]), code(row["check"]), *cells(row), row["advice"]]
        for entry in result["endpoints"]
        for row in entry["checks"]
        if row["result"] != "OK"
    ]
    if rows:
        parts.append(markdown_table(["Guardrail", "Check", "Result", "Required", "Configured", "What to change"], rows))
    if result["exceptions"]:
        columns, rows = exception_rows(result)
        parts += [f"{judged_at(result)}:", markdown_table([name.capitalize() for name in columns], rows)]
    return "\n\n".join([*parts, *notes(result), LIMITS])
