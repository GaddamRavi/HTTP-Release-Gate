"""Work out which findings of a policy review the reviewers of a pull request approved or rejected (#172).

`decide` is a pure function: no network, clock, environment or stored state. Its caller passes the facts that
GitHub's API gives, and has to make the report itself, from the base policy and the one that a merge leaves.
See docs/proposals/finding-approvals-172.md.
"""
import hashlib
import json
import re

MAX_POLICY, MAX_REPORT, MAX_COMMENTS = 65536, 1024**2, 5000
COMMAND = re.compile(r"/policy (?:findings|(approve|reject|revoke) ([0-9a-f]{32}))")
# A first line that wants to be a command, also in a quote.
ATTEMPT = re.compile(r"[\s>]*/policy(?!\S)", re.IGNORECASE)
IGNORED = ("malformed", "not_eligible", "edited", "stale_or_unknown")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    """A numeric ID or position. In Python, True is an integer too."""
    require(type(value) is int and value > 0, "an ID must be a positive integer")
    return value


def rules(report):
    """Each finding of a versioned report of `review gate`: a weakened rule of one endpoint or a removed endpoint."""
    require(report["schema_version"] == 1 and report["engine"] == "hrg", "the report must be one of review gate, version 1")
    found = []
    for row in report["findings"]:
        place = {"base_position": row["base_position"], "proposed_position": row["proposed_position"]}
        if row["match"] == "REMOVED":
            found.append(place | {"check": None, "result": "REMOVED", "base": None, "proposed": None, "cases": []})
        for rule in row["weakened"]:
            found.append(place | {name: rule[name] for name in ("check", "result", "base", "proposed", "cases")})
    require(found or report["review"] == "NO_RELAXATION_FOUND", "the report has a relaxation and names no rule for it")
    return found


def unique(comments):
    """The comments in the order of their IDs. A repeated delivery changes nothing."""
    found = {}
    for comment in comments:
        key = number(comment["id"])
        require(found.setdefault(key, comment) == comment, "one comment came with two contents")
        require(len(found) <= MAX_COMMENTS, f"more than {MAX_COMMENTS} comments")
    return [found[key] for key in sorted(found)]


def finding_id(binding, position):
    text = json.dumps(binding | {"finding": position}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def decide(**facts):
    """The state of every finding, as `judge` works it out."""
    return judge(**facts)[0]


def judge(repository_id, pull_request, commits, base_policy, report, reviewers, comments, outdated=()):
    """The state of every finding, what the IDs are bound to, and what each command is worth. Raises ValueError, KeyError or TypeError when the facts are not complete.

    pull_request  {"number", "head_sha", "author_id"}
    commits       every commit of the pull request: {"sha", "author_id", "committer_id"}, None for no account
    base_policy   bytes of the policy at the tip of the default branch
    report        bytes of the versioned report on that policy and the one that a merge of the head commit leaves
    reviewers     numeric user IDs, from the default branch
    comments      every comment: {"id", "author_id", "author_type", "last_edited_at", "body"}
    outdated      IDs of comments whose approval needs a fresh decision, from the record of decision_record.py

    A command is {"comment_id", "actor_id", "action", "finding_id", "validity", "ended_by"}: the last one of a reviewer on
    a finding COUNTS and has ENDED the one before.
    """
    require(len(base_policy) <= MAX_POLICY, f"the base policy has more than {MAX_POLICY} bytes")
    require(len(report) <= MAX_REPORT, f"the report has more than {MAX_REPORT} bytes")
    head = pull_request["head_sha"]
    require(re.fullmatch("[0-9a-f]{40}", head), "the head must be a full commit SHA")
    require(head in [commit["sha"] for commit in commits], "the head commit is not among the commits")
    involved = {pull_request["author_id"]} | {commit[who] for commit in commits for who in ("author_id", "committer_id")}
    eligible = {number(reviewer) for reviewer in reviewers} - involved

    binding = {
        "version": 1,
        "repository_id": number(repository_id),
        "pull_request": number(pull_request["number"]),
        "head_sha": head,
        "base_policy_sha256": hashlib.sha256(base_policy).hexdigest(),
        "report_sha256": hashlib.sha256(report).hexdigest(),
    }
    findings, votes, commands, last = [], {}, {}, {}
    for position, rule in enumerate(rules(json.loads(report)), 1):
        identity = finding_id(binding, position)
        findings.append({"finding": position, "id": identity} | rule)
        votes[identity] = {}

    ignored = dict.fromkeys(IGNORED, 0)
    for comment in unique(comments):
        line = comment["body"].split("\n", 1)[0].removesuffix("\r")
        command = COMMAND.fullmatch(line)
        if command is None:
            ignored["malformed"] += ATTEMPT.match(line) is not None
            continue
        action, identity = command.groups()
        if action is None:
            continue
        user, edited = comment["author_id"], comment["last_edited_at"] is not None
        command = {"comment_id": comment["id"], "actor_id": user, "action": action, "finding_id": identity}
        commands[comment["id"]] = command | {"validity": "COUNTS", "ended_by": None}
        command = commands[comment["id"]]
        if comment["author_type"] != "User" or user not in eligible:
            ignored["not_eligible"] += 1
            command["validity"] = "NOT_ELIGIBLE"
            continue
        if identity not in votes:
            ignored["stale_or_unknown"] += 1
            command["validity"] = "STALE_OR_UNKNOWN"
            continue
        if edited:
            ignored["edited"] += 1
        if edited and action != "reject":
            command["validity"] = "EDITED"
            if votes[identity].get(user) == "reject":
                continue
        elif action == "approve" and comment["id"] in outdated:
            command["validity"] = "NEEDS_RENEWAL"
        # One that counts no longer still ends the command before it, and nothing ends it in turn.
        before = last.pop((user, identity), None)
        if before is not None:
            commands[before] |= {"validity": "ENDED", "ended_by": comment["id"]}
        if command["validity"] == "COUNTS":
            last[user, identity] = comment["id"]
        # Anybody with write access can edit it, so it never helps a finding: a rejection stays, an approval ends.
        if action == "revoke" or command["validity"] != "COUNTS":
            votes[identity].pop(user, None)
        else:
            votes[identity][user] = action

    for finding in findings:
        given = votes[finding["id"]]
        for name, action in (("approved_by", "approve"), ("rejected_by", "reject")):
            finding[name] = sorted(user for user in given if given[user] == action)
        finding["state"] = "REJECTED" if finding["rejected_by"] else "APPROVED" if finding["approved_by"] else "PENDING"
    states = {finding["state"] for finding in findings}
    if not states:
        result = "NO_FINDINGS"
    elif states == {"APPROVED"}:
        result = "ALL_APPROVED"
    else:
        result = "REJECTED" if "REJECTED" in states else "PENDING"
    decided = {
        "schema_version": 1,
        "head_sha": head,
        "result": result,
        "authorizes_deployment": False,
        "findings": findings,
        "ignored": ignored,
    }
    return decided, binding, list(commands.values())
