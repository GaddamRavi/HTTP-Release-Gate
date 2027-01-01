"""Time-limited exceptions to trusted guardrails, from a trusted file of their own. An entry only covers a violation."""

import re
from datetime import datetime, timedelta, timezone

from http_release_gate.environments import CHECKS, MAX_REASON, pinned, weakened
from http_release_gate.review import NAME, require

MAX_EXCEPTIONS = 100
FIELDS = {"id", "route", "check", "allow", "reason", "owner", "expires"}
ALWAYS = ("expect-status", "error-budget")  # A live check applies these by default, so they are never absent.
STATES = ("ACTIVE", "EXPIRED", "MISMATCHED", "UNUSED")
DECLARED = "An exception is what a trusted file declares. It is no proof that somebody approved it."


class InvalidException(ValueError):
    """The text names the position of the entry and nothing from the file."""


def moment(value):
    """A UTC time to the second. YAML gives one without quotes as a datetime."""
    if type(value) is str:
        require(re.fullmatch(r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z", value))
        return datetime.fromisoformat(value[:-1]).replace(tzinfo=timezone.utc)
    require(type(value) is datetime and value.utcoffset() == timedelta(0) and value.microsecond == 0)
    return value.astimezone(timezone.utc)


def stamp(time):
    return time.replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def read_entry(entry, checks):
    from http_release_gate.suite import parse_endpoint

    require(type(entry) is dict and set(entry) == FIELDS)
    require(all(type(entry[name]) is str and re.fullmatch(NAME, entry[name]) for name in ("id", "owner")))
    require(type(entry["reason"]) is str and entry["reason"].strip() and len(entry["reason"]) <= MAX_REASON)
    check, allow = entry["check"], entry["allow"]
    require(type(check) is str and check in checks)
    require(allow is None if check == "endpoint" else allow is not None or check not in ALWAYS)
    route = parse_endpoint({"route": entry["route"]}, 1).route
    return entry["id"], (route, check), pinned(check, allow), entry["owner"], moment(entry["expires"])


def read_exceptions(path, checks):
    """The entries of the file, in its order. One that is invalid makes the whole file so."""
    from http_release_gate.suite import read_yaml

    try:
        data = read_yaml(str(path))
        require(type(data) is dict and set(data) == {"version", "exceptions"})
        require(type(data["version"]) is int and data["version"] == 1)
        require(type(data["exceptions"]) is list and len(data["exceptions"]) <= MAX_EXCEPTIONS)
    except (ValueError, OSError):
        raise InvalidException("the exception file is invalid") from None
    entries, names, scopes = [], set(), set()
    for number, row in enumerate(data["exceptions"], 1):
        try:
            entry = read_entry(row, checks)
            require(entry[0] not in names and entry[1] not in scopes)
        except (ValueError, TypeError, OverflowError):
            raise InvalidException(f"exception {number} is invalid, or repeats an ID or a scope") from None
        names.add(entry[0])
        scopes.add(entry[1])
        entries.append(entry)
    return entries


def within(check, allow, configured):
    """Whether the policy is at least as strict as the deviation that an entry permits."""
    if allow is None:
        return True
    base = dict.fromkeys(CHECKS) | {"require-key": configured["require-key"], check: allow}
    return all(row["check"] != check for row in weakened(base, configured))


def apply(entries, now, positions, rows, policy, violations):
    """Mark the violations that an entry covers, and say what became of each entry.

    `positions` has the number of each route in the guardrail file, and `rows` the judged checks by route and name.
    """
    listed = []
    for name, (route, check), allow, owner, expires in entries:
        row = rows.get((route, check))
        if now >= expires:
            state = "EXPIRED"
        elif row is not None and row["result"] == "OK":
            state = "UNUSED"
        elif row is not None and row["result"] in violations and within(check, allow, policy.get(route)):
            state, row["exception"] = "ACTIVE", name
        else:
            state = "MISMATCHED"
        where = {"guardrail": positions.get(route), "check": check}
        listed.append({"id": name, "state": state, **where, "owner": owner, "expires": stamp(expires)})
    return listed
