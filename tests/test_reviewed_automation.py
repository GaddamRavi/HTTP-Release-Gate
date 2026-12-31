"""Exercise trusted workflow code with fake GitHub responses only."""
import textwrap
import unittest
from pathlib import Path
from unittest.mock import Mock

import yaml


def workflow(name):
    path = Path(__file__).resolve().parents[1] / ".github" / "workflows" / (name + ".yml")
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    step = next(iter(config["jobs"].values()))["steps"][0]
    namespace = {"__name__": "test_workflow"}
    code = textwrap.dedent(step["run"]).splitlines()[1:-1]
    exec(compile("\n".join(code), str(path), "exec"), namespace)
    return namespace


class AutomationTest(unittest.TestCase):
    def test_volunteers(self):
        claim = workflow("issue-commands")["is_claim"]
        for body in ("/claim", "/assign", "I want to work on this.", "Please assign this to me!"):
            self.assertTrue(claim(body))
        for body in ("I want to work on this later", "Please assign this to @someone",
                     "Can I work on this?\nActually no", "/unassign", "Interested"):
            self.assertFalse(claim(body))

    def setUp(self):
        self.ns = workflow("reviewed-merges")

        def connection(*nodes):
            return {"nodes": list(nodes), "pageInfo": {"hasNextPage": False}}

        self.review = {"author": {"login": "ppsudipta"}, "state": "APPROVED", "commit": {"oid": "a"}}
        self.pr = dict(state="OPEN", isDraft=False, baseRefName="main", headRefOid="a",
                       baseRefOid="b", mergeStateStatus="CLEAN", reviewDecision=None,
                       reviewRequests={"totalCount": 0}, reviewThreads=connection(),
                       latestReviews=connection(self.review), files=connection({"path": "README.md"}),
                       commits=connection({"commit": {"oid": "a", "statusCheckRollup": {"state": "SUCCESS"}}}))

    def test_holds(self):
        eligible = self.ns["eligible"]
        self.assertTrue(eligible(self.pr))
        for change in (dict(isDraft=True), dict(mergeStateStatus="BLOCKED"),
                       dict(reviewDecision="CHANGES_REQUESTED"), dict(reviewRequests={"totalCount": 1})):
            self.assertFalse(eligible(dict(self.pr, **change)))
        self.review["commit"]["oid"] = "stale"
        self.assertFalse(eligible(self.pr))
        self.review["commit"]["oid"] = "a"
        self.pr["reviewThreads"]["nodes"].append({"isResolved": False})
        self.assertFalse(eligible(self.pr))
        for path in (".github/workflows/x.yml", "pyproject.toml", "src/security.py"):
            self.assertFalse(self.ns["safe"](path))

    def test_ci(self):
        required = self.ns["REQUIRED"]
        runs = [dict(id=i, name=k, head_sha="a", pull_requests=[{"number": 1}], conclusion="success")
                for i, k in enumerate(required)]
        jobs = [dict(name=j, conclusion="success") for group in required.values() for j in group]
        self.ns["api"] = lambda path: (dict(total_count=len(jobs), jobs=jobs) if "/jobs" in path
                                      else dict(total_count=len(runs), workflow_runs=runs))
        self.assertTrue(self.ns["green"](1, "a"))
        jobs[0]["conclusion"] = "skipped"
        self.assertFalse(self.ns["green"](1, "a"))
        runs[0]["conclusion"] = "failure"
        self.assertFalse(self.ns["green"](1, "a"))

    def test_recheck(self):
        for head in ("changed", "a"):
            api = Mock(side_effect=[[{"number": 1}], [{"filename": "README.md"}],
                                    {"status": "ahead"}, {"sha": "b"}, {"merged": True, "sha": "c"}])
            self.ns.update(api=api, green=lambda *_: True,
                           live=Mock(side_effect=[self.pr, dict(self.pr, headRefOid=head)]))
            self.ns["main"]()
            writes = [c for c in api.call_args_list if "PUT" in c.args]
            self.assertEqual(len(writes), int(head == "a"))
            if writes:
                self.assertEqual(writes[0].kwargs["sha"], "a")
