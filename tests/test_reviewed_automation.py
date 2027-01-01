"""Exercise trusted workflow code with fake GitHub responses only."""

import runpy
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import Mock

import yaml


def workflow(name, job=None):
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / (name + ".yml")
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    step = (config["jobs"][job] if job else next(iter(config["jobs"].values())))["steps"][0]

    code = textwrap.dedent(step["run"]).splitlines()[1:-1]
    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "workflow.py"
        script.write_text("\n".join(code), encoding="utf-8")
        return runpy.run_path(str(script))


class AutomationTest(unittest.TestCase):
    def test_daytime_merge_window(self):
        ns = workflow("reviewed-merges", "daily-check")
        dt = ns["dt"]
        night = dt.datetime(2027, 1, 1, 22, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
        day = night + dt.timedelta(hours=12)
        for offset in (7, 97, 187, 719):
            delta = dt.timedelta(minutes=offset)
            self.assertEqual(ns["windows"](night + delta), (night, night))
            self.assertEqual(ns["windows"](day + delta), (day, night))
        allowance = ns["allowance"]
        read = Mock(side_effect=[
            {"total_count": 0, "workflow_runs": []},
            [{"parents": [1, 2]}] * 15,
        ])
        allowance.__globals__["read"] = read
        self.assertEqual(allowance("reviewed-merges.yml", 2, "day", "night"), 5)
        self.assertIn("since=night", read.call_args.args[0])

    def test_volunteers(self):
        claim = workflow("issue-commands")["is_claim"]
        for body in (
            "/claim",
            "/assign",
            "I want to work on this.",
            "Please assign this to me!",
        ):
            self.assertTrue(claim(body))
        for body in (
            "I want to work on this later",
            "Please assign this to @someone",
            "Can I work on this?\nActually no",
            "/unassign",
            "Interested",
        ):
            self.assertFalse(claim(body))

    def setUp(self):
        self.ns = workflow("reviewed-merges")["main"].__globals__

        def connection(*nodes):
            return {"nodes": list(nodes), "pageInfo": {"hasNextPage": False}}

        self.pr = {
            "state": "OPEN",
            "isDraft": False,
            "baseRefName": "main",
            "headRefOid": "a",
            "baseRefOid": "b",
            "mergeStateStatus": "CLEAN",
            "reviewDecision": None,
            "reviewRequests": {"totalCount": 0},
            "reviewThreads": connection(),
            "latestReviews": connection(),
            "labels": connection(),
            "files": connection({"path": "README.md"}),
            "commits": connection({"commit": {"oid": "a", "statusCheckRollup": {"state": "SUCCESS"}}}),
        }

    def test_no_owner_approval_needed(self):
        self.assertTrue(self.ns["eligible"](self.pr))
        self.pr["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["state"] = "PENDING"
        self.assertFalse(self.ns["eligible"](self.pr))

    def test_holds(self):
        eligible = self.ns["eligible"]
        self.assertTrue(eligible(self.pr))
        for change in (
            {"isDraft": True},
            {"mergeStateStatus": "BLOCKED"},
            {"reviewDecision": "CHANGES_REQUESTED"},
            {"reviewDecision": "REVIEW_REQUIRED"},
            {"reviewRequests": {"totalCount": 1}},
        ):
            self.assertFalse(eligible(dict(self.pr, **change)))
        self.pr["latestReviews"]["nodes"].append({"state": "CHANGES_REQUESTED"})
        self.assertFalse(eligible(self.pr))
        self.pr["latestReviews"]["nodes"].clear()
        self.pr["labels"]["nodes"].append({"name": "no-auto-merge"})
        self.assertFalse(eligible(self.pr))
        self.pr["labels"]["nodes"].clear()
        self.pr["reviewThreads"]["nodes"].append({"isResolved": False})
        self.assertFalse(eligible(self.pr))
        for path in (".github/workflows/x.yml", "pyproject.toml", "src/security.py"):
            self.assertFalse(self.ns["safe"](path))

    def test_ci(self):
        required = self.ns["REQUIRED"]
        runs = [
            {
                "id": i,
                "name": k,
                "head_sha": "a",
                "pull_requests": [{"number": 1}],
                "conclusion": "success",
            }
            for i, k in enumerate(required)
        ]
        jobs = [{"name": j, "conclusion": "success"} for group in required.values() for j in group]
        self.ns["api"] = lambda path: (
            {"total_count": len(jobs), "jobs": jobs}
            if "/jobs" in path
            else {"total_count": len(runs), "workflow_runs": runs}
        )
        self.assertTrue(self.ns["green"](1, "a"))
        summary = next(j for j in jobs if j["name"] == "pr-summary")
        summary["conclusion"] = "skipped"
        self.assertFalse(self.ns["green"](1, "a"))
        runs[0]["head_repository"] = {"id": 1503407516}
        self.assertFalse(self.ns["green"](1, "a"))
        runs[0]["head_repository"] = {"id": 123}
        self.assertTrue(self.ns["green"](1, "a"))
        summary["conclusion"] = "failure"
        self.assertFalse(self.ns["green"](1, "a"))
        summary["conclusion"] = "skipped"
        next(j for j in jobs if j["name"] == "loopback-tests")["conclusion"] = "skipped"
        self.assertFalse(self.ns["green"](1, "a"))
        runs[0]["conclusion"] = "failure"
        self.assertFalse(self.ns["green"](1, "a"))

    def test_recheck(self):
        for head in ("changed", "a"):
            api = Mock(
                side_effect=[
                    {"sha": "b"},
                    [{"number": 1, "head": {"sha": "a"}}],
                    [{"filename": "README.md"}],
                    {"status": "ahead"},
                    {"sha": "b"},
                    {"merged": True, "sha": "c"},
                ]
            )
            self.ns.update(
                api=api,
                green=lambda *_: True,
                live=Mock(side_effect=[self.pr, dict(self.pr, headRefOid=head)]),
            )
            self.ns["main"]()
            writes = [c for c in api.call_args_list if "PUT" in c.args]
            self.assertEqual(len(writes), int(head == "a"))
            if writes:
                self.assertEqual(writes[0].kwargs["sha"], "a")

    def test_batch(self):
        for overlap, external, limit in ((False, False, 20), (True, False, 1), (False, True, 1)):
            self.check_batch(overlap, external, limit)

    def check_batch(self, overlap, external, limit):
        merged = []

        def live(n):
            pr = dict(self.pr, headRefOid=str(n), baseRefOid=str(len(merged)))
            pr["files"] = {"nodes": [{"path": f"{n}.md"}], "pageInfo": {"hasNextPage": False}}
            pr["commits"] = {"nodes": [{"commit": {"oid": str(n), "statusCheckRollup": {"state": "SUCCESS"}}}]}
            return pr

        def api(path, method="GET", **data):
            if path.endswith("/commits/main"):
                return {"sha": "outside" if external and merged else str(len(merged))}
            if "/pulls?" in path:
                return [{"number": i, "head": {"sha": str(i)}} for i in range(1, 24)]
            if "/compare/0..." in path:
                return {"status": "ahead"}
            n = int(path.split("/")[-2])
            if path.endswith("/files?per_page=100"):
                file = {"filename": f"{n}.md"}
                if overlap and n > 1:
                    file["previous_filename"] = "1.md"
                return [file]
            self.assertEqual(method, "PUT")
            self.assertEqual(data["sha"], str(n))
            merged.append(n)
            return {"merged": True, "sha": str(len(merged))}

        self.ns.update(api=api, live=live, green=lambda n, _sha: n != 3)
        self.ns["main"]()
        self.assertEqual(merged, [n for n in range(1, 24) if n != 3][:limit])
