"""Run the check of the GitHub policy guardrails example against a pull request in temporary Git repositories."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / "examples/github-policy-guardrails.yml").read_text(encoding="utf-8"))
STEPS = WORKFLOW["jobs"]["policy-guardrails"]["steps"]
DAILY = yaml.safe_load((ROOT / "examples/github-guardrail-exceptions.yml").read_text(encoding="utf-8"))
GUARDRAILS = "version: 1\nendpoints:\n  - route: /\n    max-p95-ms: 200\n"
LOOSE = GUARDRAILS.replace("200", "9000")


def exceptions(allow, expires="9999-01-01T00:00:00Z"):
    entry = f"id: EX-1\n    route: /\n    check: max-p95-ms\n    allow: {allow}\n    reason: HIDDEN\n    owner: team\n    expires: {expires}\n"
    return f"version: 1\nexceptions:\n  - {entry}"


def policy(p95, samples=20):
    return f"port: 1\nendpoints:\n  - route: /\n    max-p95-ms: {p95}\n    # The rest of the endpoint.\n    # HIDDEN\n    samples: {samples}\n"


@unittest.skipIf(os.name == "nt", "the job runs on Linux")
class GitHubPolicyGuardrails(unittest.TestCase):
    def check(self, ancestor, main, proposed, step=STEPS[-1]):
        """Exit code and job summary. Each side has the files of its commit, with None for a file that it deletes."""
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            remote, repo, command, summary = work / "remote", work / "repo", work / "http-release-gate", work / "job.md"
            command.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m http_release_gate.cli "$@"\n')
            command.chmod(0o755)
            env = {
                "PATH": f"{work}:{os.environ['PATH']}",
                "PYTHONPATH": str(ROOT),
                "HOME": temp,
                "RUNNER_TEMP": temp,
                "GITHUB_STEP_SUMMARY": str(summary),
                "GIT_CONFIG_NOSYSTEM": "1",
            }

            def git(*args, cwd=remote):
                identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid")
                run = subprocess.run(["git", *identity, *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)
                return run.stdout.strip()

            def commit(files):
                for name, content in files.items():
                    if content is None:
                        (remote / name).unlink()
                    else:
                        (remote / name).write_text(content)
                git("add", "-A")
                git("commit", "-q", "--allow-empty", "-m", "change")

            remote.mkdir()
            git("init", "-q", "-b", "main")
            commit(ancestor)
            git("checkout", "-q", "-b", "proposed")
            commit(proposed)
            env["PROPOSED"] = git("rev-parse", "HEAD")
            git("checkout", "-q", "main")
            commit(main)
            git("clone", "-q", "--single-branch", str(remote), str(repo), cwd=work)
            run = subprocess.run(["bash", "-e", "-c", step["run"]], check=False, cwd=repo, env=env, capture_output=True)
            return run.returncode, summary.read_text(encoding="utf-8")

    def test_the_policy_that_a_merge_leaves_is_checked(self):
        old = {"guardrails.yml": GUARDRAILS, "gate.yml": policy(200)}
        for main, proposed, code, text in (
            ({}, {"gate.yml": policy(100)}, 0, "compliant\n"),
            ({}, {"gate.yml": policy(201)}, 1, "violation\n"),
            ({}, {"gate.yml": None}, 2, "not possible."),
            ({}, {"gate.yml": "port: HIDDEN\n"}, 2, "not possible."),
            ({}, {"gate.yml": policy(200).replace("  - route: /\n", "  - route: /\n    require-key: HIDDEN\n")}, 0, "compliant\n"),
            # The pull request is behind: the default branch has a stricter policy and guardrail by now.
            ({"guardrails.yml": GUARDRAILS.replace("200", "150"), "gate.yml": policy(150)}, {"gate.yml": policy(200, 30)}, 0, "compliant\n"),
            # A violation that is on the default branch already is still one.
            ({"gate.yml": policy(900)}, {"README": "x"}, 1, "violation\n"),
            ({"gate.yml": policy(150)}, {"gate.yml": policy(100)}, 2, "not possible."),  # A conflict.
        ):
            with self.subTest(main=main, proposed=proposed):
                result, summary = self.check(old, main, proposed)
                self.assertEqual(result, code)
                self.assertTrue(summary.startswith(f"### Policy guardrails: {text}"), summary)
                self.assertNotIn("HIDDEN", summary)

    def test_a_pull_request_cannot_loosen_its_own_guardrail(self):
        old = {"guardrails.yml": GUARDRAILS, "gate.yml": policy(200)}
        for change in ({"guardrails.yml": LOOSE}, {"guardrails.yml": None}):
            self.assertEqual(self.check(old, {}, {"gate.yml": policy(900)} | change)[0], 1)
        # Without a guardrail file on the default branch there is nothing to hold the policy to, whatever the change adds.
        code, summary = self.check({"gate.yml": policy(200)}, {}, {"guardrails.yml": LOOSE})
        self.assertEqual(code, 2)
        self.assertIn("not possible.", summary)

    def test_the_exceptions_of_the_default_branch_count(self):
        old = {"guardrails.yml": GUARDRAILS, "gate.yml": policy(200)}
        for main, change, code, text in (
            ({"exceptions.yml": exceptions(300)}, {}, 0, "excepted\n"),
            ({"exceptions.yml": exceptions(299)}, {}, 1, "violation\n"),
            ({"exceptions.yml": exceptions(300, "2020-01-01T00:00:00Z")}, {}, 1, "violation\n"),
            ({"exceptions.yml": "version: 1\n"}, {}, 2, "not possible."),
            # The pull request brings its own one.
            ({}, {"exceptions.yml": exceptions(300)}, 1, "violation\n"),
        ):
            with self.subTest(main=main, change=change):
                result, summary = self.check(old, main, {"gate.yml": policy(300)} | change)
                self.assertEqual(result, code)
                self.assertTrue(summary.startswith(f"### Policy guardrails: {text}"), summary)
                self.assertNotIn("HIDDEN", summary)
        # It renews the one that has expired.
        old["exceptions.yml"] = exceptions(300, "2020-01-01T00:00:00Z")
        self.assertEqual(self.check(old, {}, {"gate.yml": policy(300), "exceptions.yml": exceptions(300)})[0], 1)

    def test_the_daily_check_of_the_default_branch(self):
        step = DAILY["jobs"]["guardrail-exceptions"]["steps"][-1]
        for files, code, text in (
            ({"exceptions.yml": exceptions(300)}, 0, "excepted\n"),
            ({"exceptions.yml": exceptions(300, "2020-01-01T00:00:00Z")}, 1, "violation\n"),
            ({}, 2, "not possible."),
        ):
            with self.subTest(files=files):
                result, summary = self.check({"guardrails.yml": GUARDRAILS, "gate.yml": policy(300)} | files, {}, {}, step)
                self.assertEqual(result, code)
                self.assertTrue(summary.startswith(f"### Policy guardrails: {text}"), summary)

    def test_only_the_default_branch_is_checked_out(self):
        # YAML reads the key `on` as true.
        self.assertEqual(list(WORKFLOW[True]), ["pull_request_target"])
        self.assertEqual(WORKFLOW["permissions"], {"contents": "read"})
        checkouts = [step.get("with", {}) for step in STEPS if step.get("uses", "").startswith("actions/checkout@")]
        self.assertEqual(checkouts, [{"fetch-depth": 0, "persist-credentials": False}])
        self.assertEqual(set(DAILY[True]), {"schedule", "workflow_dispatch"})
        self.assertEqual(DAILY["permissions"], {"contents": "read"})


if __name__ == "__main__":
    unittest.main()
