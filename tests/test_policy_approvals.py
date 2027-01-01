"""The layer around the decisions, against a made-up GitHub API on loopback, and the steps of the example workflow."""

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

import yaml

from tools import policy_approvals as P

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / "examples/github-policy-approvals.yml").read_text(encoding="utf-8"))
A, B, C = 11, 12, 13
OLD, HEAD, TIP, FORK = "a" * 40, "b" * 40, "c" * 40, "f" * 40


def policy(**settings):
    return json.dumps({"port": 1, "endpoints": [{"route": "/private", "name": "private-name", **settings}]})


def commit(oid, author, committer=None):
    user = {"databaseId": author}
    return {"commit": {"oid": oid, "author": {"user": user}, "committer": committer and {"user": committer}}}


def comment(identity, author, body, edited=None, kind="User", created="2026-12-29T00:00:00Z"):
    who = author and {"__typename": kind, "databaseId": author}
    times = {"createdAt": created, "lastEditedAt": edited}
    return {"fullDatabaseId": str(identity), **times, "body": body, "author": who}


class GitHub(BaseHTTPRequestHandler):
    """Answers the queries of the tool from `state`, two nodes to a page."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        state = self.server.state
        state["compared"].append((self.headers["Authorization"], self.path))
        self.answer(state["status"], {"merge_base_commit": {"sha": FORK}})

    def answer(self, status, content):
        body = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        state = self.server.state
        call = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        given = call["variables"]
        state["asked"].append((self.headers["Authorization"], given["owner"], given["name"], given.get("number")))
        if "file" in given:
            text = state["files"].get(given["file"])
            blob = {"byteSize": len(text or ""), "isBinary": False, "isTruncated": False, "text": text}
            answer = {"object": text and blob | state["blob"]}
        elif page := re.search(r"page: (\w+)", call["query"]):
            nodes, start = state[page[1]], int(given["after"] or 0)
            more = {"hasNextPage": start + 2 < len(nodes), "endCursor": str(start + 2)}
            count = len(nodes) + state["missing"]
            answer = {"page": {"totalCount": count, "pageInfo": more, "nodes": nodes[start : start + 2]}}
            answer = {"pullRequest": answer | {"headRefOid": state["moved"] if start else HEAD}}
        else:
            branch = {"name": "main", "target": {"oid": TIP}}
            answer = {"databaseId": 1001, "defaultBranchRef": branch, "pullRequest": state["pull"]}
        self.answer(state["status"], {"data": {"repository": answer}} | state["extra"])


class PolicyApprovals(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), GitHub)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.state = self.server.state = {
            "asked": [],
            "compared": [],
            "status": 200,
            "extra": {},
            "blob": {},
            "missing": 0,
            "moved": HEAD,
            "pull": {"state": "OPEN", "baseRefName": "main", "headRefOid": HEAD, "author": {"databaseId": C}}
            | {"deleted": {"pageInfo": {"hasNextPage": False}, "nodes": []}},
            "commits": [commit(OLD, C), commit("d" * 40, None), commit(HEAD, C)],
            "comments": [],
            "files": {
                f"{TIP}:gate.yml": policy(**{"max-p99-ms": 400, "max-error-pct": 1}),
                f"{FORK}:gate.yml": policy(**{"max-p99-ms": 400, "max-error-pct": 1}),
                f"{HEAD}:gate.yml": policy(**{"max-error-pct": 5}),
                f"{TIP}:.github/policy-reviewers.yml": f"reviewers:\n  - {A} # alice\n  - {B}\n",
            },
        }
        self.env = {
            "GITHUB_REPOSITORY": "example/shop",
            "GITHUB_TOKEN": "made-up",
            "GITHUB_API_URL": f"http://127.0.0.1:{self.server.server_port}",
            "GITHUB_GRAPHQL_URL": f"http://127.0.0.1:{self.server.server_port}/graphql",
            "PULL_REQUEST": "42",
            "GITHUB_RUN_ID": "4711",
        }

    def run_tool(self, *options):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, self.env),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = P.main([*map(str, options)])
        return code, out.getvalue(), err.getvalue()

    def findings(self):
        """The ID and the state of each row of the published table."""
        code, text, _ = self.run_tool()
        self.assertEqual(code, 0)
        rows = [line.split(" | ") for line in text.splitlines() if line.startswith("| `")]
        return text, [(row[0][3:-1], row[5]) for row in rows]

    def test_decisions_on_several_pages(self):
        text, rows = self.findings()
        self.assertTrue(text.startswith(f"### Policy decisions: pending\n\nFor commit {HEAD}.\n"))
        self.assertEqual([state for _, state in rows], ["PENDING", "PENDING"])
        one, two = [identity for identity, _ in rows]
        self.state["comments"] = [
            comment(8213712664, A, f"/policy approve {one}\nprivate reason"),
            comment(8213712665, C, f"/policy approve {two}"),
            comment(8213712666, None, "a deleted account"),
            comment(8213712667, B, f"/policy approve {two}", "2026-12-30T00:00:00Z"),
            comment(8213712668, 15, f"/policy approve {two}", kind="Bot"),
            comment(8213712669, B, f"/policy reject {two}"),
        ]
        text, rows = self.findings()
        self.assertEqual(rows, [(one, "APPROVED"), (two, "REJECTED")])
        self.assertIn("### Policy decisions: rejected\n", text)
        self.assertIn("| 1 → 1 | error-budget: looser | 1 | 5 | APPROVED | 11 | - |", text)
        self.assertIn("| 1 → 1 | max-p99-ms: removed | 400 | - | REJECTED | - | 12 |", text)
        self.assertIn("Ignored commands: 2 not eligible, 1 edited.", text)
        self.assertNotIn("private", text)
        self.assertEqual({asked[0] for asked in self.state["asked"]}, {"Bearer made-up"})
        self.assertEqual(
            {asked[1:] for asked in self.state["asked"]} - {("example", "shop", None)}, {("example", "shop", 42)}
        )

    def test_each_run_continues_the_record(self):
        one, two = [identity for identity, _ in self.findings()[1]]
        self.state["comments"] = [
            comment(1, A, f"/policy approve {one}\nReason: T-1"),
            comment(2, B, f"/policy reject {two}"),
        ]
        with tempfile.TemporaryDirectory() as work:
            file = Path(work, "record.json")
            code, text, _ = self.run_tool("--record", file)
            self.assertEqual((code, text), (0, self.findings()[0]))
            first = json.loads(file.read_bytes())
            self.assertEqual([entry["run"] for entry in first["entries"]], [4711] * 6)
            self.assertEqual((first["repository_id"], first["pull_request"]), (1001, 42))

            self.state["comments"].pop()
            self.env["GITHUB_RUN_ID"] = "4712"
            code, text, _ = self.run_tool("--record", file)
            self.assertEqual(code, 0)
            self.assertIn("\nRecorded commands that were edited or deleted since: 1. The record has them.\n", text)
            self.assertNotIn("fresh decision", text)  # Nobody had approved the finding.
            made = json.loads(file.read_bytes())
            self.assertEqual(made["entries"][:6], first["entries"])
            self.assertEqual([(row["run"], row["validity"]) for row in made["entries"][6:]], [(4712, "DELETED")])

            # Without a state there is no new record, and an old one that does not fit gives no state.
            for change, saved in (({"status": 502}, made), ({}, made | {"pull_request": 43}), ({}, [])):
                raw = json.dumps(saved).encode()
                file.write_bytes(raw)
                with self.subTest(change), mock.patch.dict(self.state, change):
                    code, text, err = self.run_tool("--record", file)
                    self.assertEqual((code, text, file.read_bytes()), (2, "", raw))
                    self.assertRegex(err, r"\ANo state: .+\n\Z")

    def test_a_missing_record_is_told_from_an_empty_history(self):
        one = self.findings()[1][0][0]
        self.state["comments"] = [comment(1, A, f"/policy approve {one}")]

        def deleted(*authors, more=False):
            nodes = [{"deletedCommentAuthor": who} for who in authors]
            return {"pull": self.state["pull"] | {"deleted": {"pageInfo": {"hasNextPage": more}, "nodes": nodes}}}

        bot, user = {"__typename": "Bot"}, {"__typename": "User"}
        result = "### Policy decisions: pending\n"
        for name, (body, kind, change, history) in {
            "nothing before": ("text", "User", {}, "EMPTY"),
            "a published result": (result, "Bot", {}, "MISSING"),
            "a run without a state": (result.replace("pending", "not possible."), "Bot", {}, "EMPTY"),
            "a person's comment with that title": (result, "User", {}, "EMPTY"),
            "an outsider's comment is gone": ("text", "User", deleted(user | {"databaseId": C}), "EMPTY"),
            "a reviewer's comment is gone": ("text", "User", deleted(user | {"databaseId": B}), "MISSING"),
            "a bot's comment is gone": ("text", "User", deleted(bot), "MISSING"),
            "a comment of a deleted account is gone": ("text", "User", deleted(None), "MISSING"),
            "more than a page is gone": ("text", "User", deleted(more=True), "MISSING"),
        }.items():
            comments = [*self.state["comments"], comment(2, C, body, kind=kind)]
            with (
                self.subTest(name),
                tempfile.TemporaryDirectory() as work,
                mock.patch.dict(self.state, change | {"comments": comments}),
            ):
                file = Path(work, "record.json")
                code, text, _ = self.run_tool("--record", file)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(file.read_bytes())["entries"][0]["history"], history)
                self.assertEqual("An earlier record should exist and was not found." in text, history == "MISSING")
                # An approval from before a gap does not count: nobody can see what was removed.
                self.assertEqual("| APPROVED |" in text, history == "EMPTY")

    def test_the_author_of_an_earlier_commit_does_not_count(self):
        self.state["commits"][0] = commit(OLD, C, {"databaseId": A})
        one = self.findings()[1][0][0]
        self.state["comments"] = [comment(1, A, f"/policy approve {one}")]
        self.assertEqual(self.findings()[1][0], (one, "PENDING"))

    def test_no_finding(self):
        self.state["files"][f"{HEAD}:gate.yml"] = self.state["files"][f"{TIP}:gate.yml"]
        text, rows = self.findings()
        self.assertEqual(rows, [])
        self.assertIn("### Policy decisions: no findings\n", text)
        self.assertNotIn("/policy approve", text)

    def test_a_branch_that_is_behind_undoes_nothing(self):
        files = self.state["files"]
        for old in (policy(**{"max-p99-ms": 900}), None):
            files[f"{FORK}:gate.yml"] = files[f"{HEAD}:gate.yml"] = old
            self.assertEqual(self.findings()[1], [])
        self.assertEqual(
            set(self.state["compared"]),
            {("Bearer made-up", f"/repos/example/shop/compare/{TIP}...{HEAD}?per_page=1&page=2")},
        )

        # Both sides changed the policy: only the change of the pull request is a finding.
        text = "port: 1\nendpoints:\n- max-p99-ms: {}\n  route: /private\n  name: private-name\n  max-error-pct: {}\n"
        for oid, limits in {FORK: (900, 1), TIP: (400, 1), HEAD: (900, 5)}.items():
            files[f"{oid}:gate.yml"] = text.format(*limits)
        text, rows = self.findings()
        self.assertEqual(len(rows), 1)
        self.assertIn("| 1 → 1 | error-budget: looser | 1 | 5 | PENDING |", text)

    def test_without_every_fact_there_is_no_state(self):
        pull, files, many = self.state["pull"], self.state["files"], [comment(i, C, "text") for i in range(1, 5)]
        list_of_reviewers = f"{TIP}:.github/policy-reviewers.yml"
        for name, change in {
            "an error of the server": {"status": 502},
            "a partial answer": {"extra": {"errors": [{"message": "private"}]}},
            "a missing comment": {"missing": 1},
            "too many comments": {"comments": many, "missing": 5000},
            "a push while it reads": {"comments": many, "moved": "e" * 40},
            "a merged pull request": {"pull": pull | {"state": "MERGED"}},
            "another target branch": {"pull": pull | {"baseRefName": "release"}},
            "a cut file": {"blob": {"isTruncated": True}},
            "a binary file": {"blob": {"isBinary": True}},
            "a large file": {"blob": {"byteSize": 65537}},
            "no policy in the head commit": {"files": files | {f"{HEAD}:gate.yml": None}},
            "a conflict with the default branch": {"files": files | {f"{FORK}:gate.yml": policy()}},
            "an invalid policy": {"files": files | {f"{HEAD}:gate.yml": "port: private\n"}},
            "no list of reviewers": {"files": files | {list_of_reviewers: None}},
            "an empty list": {"files": files | {list_of_reviewers: "reviewers: []\n"}},
            "a login in the list": {"files": files | {list_of_reviewers: "reviewers: [private]\n"}},
            "another key": {"files": files | {list_of_reviewers: "reviewers: [1]\nteams: [private]\n"}},
        }.items():
            with self.subTest(name), mock.patch.dict(self.state, change):
                code, out, err = self.run_tool()
                self.assertEqual((code, out), (2, ""))
                self.assertRegex(err, r"\ANo state: .+\n\Z")
                self.assertNotIn("private", err)


@unittest.skipIf(os.name == "nt", "the jobs run on Linux")
class Workflow(unittest.TestCase):
    def run_step(self, job, step, **commands):
        """Run a step with stand-ins for the programs that it calls."""
        step, = [row["run"] for row in WORKFLOW["jobs"][job]["steps"] if row.get("name") == step]
        with tempfile.TemporaryDirectory() as work:
            for name, script in commands.items():
                Path(work, name).write_text(f"#!/bin/sh\n{script}\n")
                Path(work, name).chmod(0o755)
            env = {
                "PATH": f"{work}:{os.environ['PATH']}",
                "RUNNER_TEMP": work,
                "GITHUB_OUTPUT": f"{work}/output",
                "GITHUB_STEP_SUMMARY": f"{work}/summary",
                "GITHUB_REPOSITORY": "example/shop",
                "GITHUB_RUN_ID": "7",
                "GITHUB_WORKFLOW_REF": "example/shop/.github/workflows/decide.yml@refs/heads/main",
                "NAME": "policy-decisions-42",
                "PULL_REQUEST": "42",
                "TEXT": os.environ.get("TEXT", ""),
            }
            run = subprocess.run(
                ["bash", "-e", "-c", step],
                check=False,
                env=env,
                capture_output=True,
                text=True,
            )
            files = [Path(work, name) for name in ("output", "summary")]
            return run.returncode, run.stdout, *[file.read_text() if file.exists() else "" for file in files]

    def test_the_text_goes_to_the_next_job_only_with_a_state(self):
        decided = "-m tools.policy_approvals --record policy-decisions.json \n| a |\n"
        recorded = "-m tools.decision_record policy-decisions.json \n| a |\n"
        show = """for option; do printf '%s ' "${option##*/}"; done; printf '\\n| a |\\n'"""
        self.assertEqual(
            self.run_step("decide", "Decide", python3=show),
            (0, "", f"text<<END_OF_DECISIONS\n{decided}END_OF_DECISIONS\n", decided + recorded),
        )
        self.assertEqual(self.run_step("decide", "Decide", python3="echo part; exit 2"), (2, "", "", ""))

    @unittest.skipUnless(shutil.which("jq"), "the filters need jq")
    def test_only_a_record_of_this_workflow_is_continued(self):
        def artifact(run, created, head=1001, expired=False):
            owner = {"id": run, "repository_id": 1001, "head_repository_id": head}
            return {"created_at": f"2026-12-{created}T00:00:00Z", "expired": expired, "workflow_run": owner}

        listed = [
            artifact(1, 20),
            artifact(2, 22),
            artifact(3, 23, head=2002),
            artifact(4, 24),
            artifact(5, 25),
            artifact(6, 26, expired=True),
        ]
        ours = ".github/workflows/decide.yml"
        runs = {
            1: ("issue_comment", ours),
            2: ("issue_comment", f"{ours}@refs/heads/main"),
            3: ("issue_comment", ours),
            4: ("workflow_dispatch", ours),
            5: ("issue_comment", ".github/workflows/other.yml"),
            6: ("issue_comment", ours),
        }
        # Stands in for `gh`: the last option is the filter of `gh api`, which jq applies here.
        answers = "\n".join(
            f"*/actions/runs/{run}) answer='{json.dumps(dict(zip(('event', 'path'), made)))}' ;;"
            for run, made in runs.items()
        )
        gh = f"""case "$1 $2" in
run*) echo "$@" >> "$RUNNER_TEMP/summary"; exit 0 ;;
*/artifacts*) exit 9 ;; # Without --paginate the later pages are missing.
esac
for option; do last=$option; done
case "$3 $2" in
*"/actions/artifacts?name=policy-decisions-42&per_page=100"*) answer='{{}}' ;;
{answers}
esac
printf '%s' "$answer" | jq -r "$last" """
        for shown, run in ((listed, 2), (listed[:1], 1), (listed[2:], None), ([], None)):
            with self.subTest(run=run):
                script = gh.replace("{}", json.dumps({"artifacts": shown}))
                code, _, _, downloaded = self.run_step("decide", "Get the last record", gh=script)
                self.assertEqual(code, 0)
                self.assertEqual(downloaded[:15].strip(), f"run download {run}" if run else "")
                self.assertIn("--name policy-decisions-42 --dir " if run else "", downloaded)
        self.assertNotEqual(self.run_step("decide", "Get the last record", gh="exit 1")[0], 0)

    def test_the_record_that_was_written_is_kept(self):
        steps = {step.get("name"): step for step in WORKFLOW["jobs"]["decide"]["steps"]}
        kept, fetched = steps["Keep the record"]["with"], steps["Get the last record"]["env"]["NAME"]
        self.assertEqual(kept["name"], fetched)
        self.assertEqual(kept["path"], "${{ runner.temp }}/policy-decisions.json")
        self.assertEqual(list(steps)[-3:], ["Get the last record", "Decide", "Keep the record"])

    def test_a_missing_state_is_published_too(self):
        show = 'printf "%s\\n" "$@"'
        with mock.patch.dict(os.environ, {"TEXT": "### $(touch x) `id`\n@file"}):
            code, out, *_ = self.run_step("publish", "Publish", gh=show)
        self.assertEqual(code, 0)
        self.assertIn("repos/example/shop/issues/42/comments\n-f\nbody=### $(touch x) `id`\n@file\n", out)
        out = self.run_step("publish", "Publish", gh=show)[1]
        self.assertIn("body=### Policy decisions: not possible. No finding counts as approved.", out)

    def test_only_the_job_without_policies_can_write(self):
        jobs = WORKFLOW["jobs"]
        self.assertEqual(WORKFLOW["permissions"], {})
        self.assertEqual(
            jobs["decide"]["permissions"],
            {"actions": "read", "contents": "read", "pull-requests": "read"},
        )
        self.assertEqual(jobs["publish"]["permissions"], {"pull-requests": "write"})
        self.assertEqual(list(WORKFLOW[True]), ["issue_comment"])  # YAML 1.1 reads the key `on` as true.
        self.assertIn(" ".join(jobs["decide"]["if"].split()), " ".join(WORKFLOW["concurrency"]["group"].split()))


if __name__ == "__main__":
    unittest.main()
