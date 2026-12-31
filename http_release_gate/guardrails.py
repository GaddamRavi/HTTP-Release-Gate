"""Hold a native policy to minimum requirements from a trusted file. Nothing is requested or measured."""

from http_release_gate.environments import CHECKS, ON_A_KEY, SHOWN, effective, shown, weakened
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
    return {"check": check, "result": result, **values, "advice": advice(check, result, values["required"])}


def compare(guardrails, policy):
    trusted, proposed = read_guardrails(guardrails), read_policy(policy)
    endpoints = []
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
    results = [row["result"] for entry in endpoints for row in entry["checks"]]
    totals = {result.lower(): results.count(result) for result in RESULTS}
    violated = any(result in VIOLATIONS for result in results)
    return {
        "schema_version": 1,
        "review": "NOT_COMPARABLE" if totals["not_comparable"] else "VIOLATION" if violated else "COMPLIANT",
        "authorizes_deployment": False,
        "totals": {"checks": len(results)} | totals,
        "endpoints": endpoints,
        "without_guardrail": len(proposed.keys() - trusted.keys()),
    }


def counted(result):
    totals = result["totals"]
    return (
        f"{totals['checks']} checks at {len(result['endpoints'])} endpoints: {totals['ok']} ok, "
        f"{totals['missing']} missing, {totals['looser']} looser, {totals['different']} different, "
        f"{totals['not_comparable']} not comparable"
    )


def cells(row):
    """The result, the required and the configured value."""

    def text(value):
        if value is None:
            return "present" if row["check"] == "endpoint" else "not shown"
        if row["check"] == "expect-status":
            return ", ".join(map(str, value))
        return f"{value}%" if row["check"] == "error-budget" else str(value)

    configured = text(row["configured"]) if row["present"] else "absent"
    return [row["result"].lower().replace("_", " "), text(row["required"]), configured]


def notes(result):
    """What was left out."""
    count = result["without_guardrail"]
    return [f"Endpoints of the policy without a guardrail: {count}. Nothing was checked there."] if count else []


def show_guardrails(result):
    print(f"{result['review']} | {counted(result)}")
    for entry in result["endpoints"]:
        table = [["check", "result", "required", "configured"], *([row["check"], *cells(row)] for row in entry["checks"])]
        widths = [max(map(len, column)) for column in zip(*table)]
        where = "" if entry["policy"] is None else f", endpoint {entry['policy']} of the policy"
        print(f"\nguardrail {entry['guardrail']}{where}")
        for columns in table:
            print("  " + "  ".join(text.ljust(width) for text, width in zip(columns, widths)).rstrip())
        for row in entry["checks"]:
            if row["advice"]:
                print(f"  -> {row['check']}: {row['advice']}")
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
    return "\n\n".join([*parts, *notes(result), LIMITS])
