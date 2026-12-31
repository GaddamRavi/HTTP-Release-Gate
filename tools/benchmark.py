"""Run from the repository root with python -m tools.benchmark. All inputs are offline."""

import argparse
import json
import math
import os
import platform
import re
import statistics
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

import yaml

from http_release_gate import review

ROOT = Path(__file__).resolve().parents[1]
WARMUPS = 2
COUNTS = (20, 1000, 10000)


def measure(run, verify, trials, clock=time.perf_counter_ns):
    """Keep output checks outside the timer and verify even discarded warm-ups."""
    elapsed = []
    for i in range(WARMUPS + trials):
        start = clock()
        result = run()
        duration = clock() - start
        verify(result)
        if i >= WARMUPS:
            elapsed.append(duration / 1_000_000)
    elapsed.sort()
    return {
        "median_ms": statistics.median(elapsed),
        "p95_ms": elapsed[math.ceil(0.95 * trials) - 1],
    }


def cli(args, expected_exit, verify, trials):
    command = [sys.executable, "-m", "http_release_gate", *args]

    def invoke():
        return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=30, check=False)

    def check(process):
        if process.returncode != expected_exit or not verify(process.stdout.decode("utf-8").strip()):
            raise ValueError(f"Unexpected CLI result for {args[0]} (exit {process.returncode})")

    return measure(invoke, check, trials)


def check_review(result, count, relaxed):
    if isinstance(result, str):
        result = json.loads(result)
    expected = "REVIEW" if relaxed else "NO_RELAXATION_FOUND"
    if result["engine"] != "k6" or result["review"] != expected:
        raise ValueError("Unexpected policy review decision")
    if not relaxed:
        if result["examples"]:
            raise ValueError("Identical policies should have no counterexamples")
        return True
    example = result["examples"]["NEWLY_ACCEPTED"]
    old, new = example["base"], example["proposed"]
    if not (
        old["count"] == new["count"] == count
        and old["decision"] == "BLOCK"
        and new["decision"] == "PASS"
        and 200 < old["p95_ms"] <= 250
    ):
        raise ValueError("Incorrect p95 relaxation example")
    return True


def benchmark(directory, trials):
    version = r"http-release-gate \d+\.\d+\.\d+"
    wall = {"version": cli(["--version"], 0, lambda s: re.fullmatch(version, s), trials)}
    cpu = {}
    for size in (1, 20):
        policy = directory / "gate.yml"
        routes = "".join(f"  - route: /item-{i}\n" for i in range(size))
        policy.write_text("port: 8001\nendpoints:\n" + routes, encoding="utf-8")
        expected = f"Valid policy. Endpoints: {size}. No requests sent."
        wall[f"validate_{size}"] = cli(
            ["--validate-config", policy], 0, lambda s, expected=expected: s == expected, trials
        )

    base = directory / "base.json"
    head = directory / "head.json"
    before = {"thresholds": {"http_req_duration": ["p(95)<=200"]}}
    base.write_text(json.dumps(before), encoding="utf-8")
    for limit in (200, 250):
        after = {"thresholds": {"http_req_duration": [f"p(95)<={limit}"]}}
        head.write_text(json.dumps(after), encoding="utf-8")
        relaxed = limit > 200
        for count in COUNTS:
            label = f"review_k6_{count}_p95_200_to_{limit}"
            args = ["review", "k6", base, head, "--count", str(count), "--json"]
            verify = partial(check_review, count=count, relaxed=relaxed)
            wall[label] = cli(args, int(relaxed), verify, trials)
            old = review.k6(before, count)
            new = review.k6(after, count)
            cpu[label] = measure(partial(review.review, old, new), verify, trials, time.process_time_ns)
    return {"cli_wall": wall, "review_cpu": cpu}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=20)
    parser.add_argument("--revision", help="Full commit ID for a source archive (default: git HEAD)")
    args = parser.parse_args()
    if not 1 <= args.trials <= 100:
        parser.error("use 1 to 100 trials")
    revision = args.revision
    if revision is None and (ROOT / ".git").exists():
        try:
            revision = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            parser.error("pass --revision with the full source commit ID")
    if not revision or not re.fullmatch(r"[0-9a-f]{40}", revision):
        parser.error("expected a full GitHub commit ID")

    with tempfile.TemporaryDirectory() as tmp:
        result = benchmark(Path(tmp), args.trials)
    try:
        memory_mib = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    except (AttributeError, OSError, ValueError):
        memory_mib = None
    print(json.dumps({
        "revision": revision,
        "python": platform.python_version(),
        "pyyaml": yaml.__version__,
        "os": platform.system(),
        "architecture": platform.machine(),
        "logical_cpus": os.cpu_count(),
        "physical_memory_mib": memory_mib,
        "warmups": WARMUPS,
        "trials": args.trials,
        "percentile": "nearest-rank",
        **result,
    }, indent=2))


if __name__ == "__main__":
    main()
