"""Bridge GitHub Actions inputs to the CLI without evaluating them as shell code."""
import json
import os
import subprocess
import sys
from pathlib import Path


def main():
    cli = Path(__file__).resolve().parents[1] / "release_check.py"
    command = [sys.executable, "-E", "-s", str(cli), "--format=json"]
    for option, name in (("port", "PORT"), ("config", "CONFIG"), ("junit", "JUNIT"), ("html", "HTML"),
                         ("timeout-ms", "TIMEOUT"), ("expect-json", "EXPECT"), ("route", "ROUTE"), ("work", "WORK"),
                         ("ready", "READY"), ("samples", "SAMPLES"), ("min-pct", "MIN"),
                         ("baseline-port", "BASELINE"), ("max-drop-pp", "DROP"),
                         ("max-p95-ms", "P95"), ("require-key", "KEY"), ("ca-file", "CA"),
                         ("save-shape", "SAVE_SHAPE"), ("check-shape", "CHECK_SHAPE")):
        value = os.environ.get("CHECK_" + name)
        if value:
            command.append(f"--{option}={value}")
    raw_ignore = os.environ.get("CHECK_IGNORE_FIELDS", "")
    for item in raw_ignore.replace(",", "\n").splitlines():
        field = item.strip()
        if field:
            command.append(f"--ignore-field={field}")
    for name, option in (("CHECK_HTTPS", "--https"), ("CHECK_AUTH", "--auth-env=HTTP_RELEASE_GATE_AUTHORIZATION")):
        flag = os.environ.get(name, "false").lower()
        if flag not in ("true", "false"):
            print(f"{name} must be true or false", file=sys.stderr)
            return 2
        if flag == "true":
            command.append(option)
    method = os.environ.get("CHECK_METHOD", "GET")
    if method not in ("GET", "HEAD", "POST"):
        print("method must be GET, HEAD or POST", file=sys.stderr)
        return 2
    if method == "POST":
        command.extend(["--method=POST", "--json-env=HTTP_RELEASE_GATE_JSON"])
    elif method == "HEAD":
        command.append("--method=HEAD")
    result = subprocess.run(command, stdout=subprocess.PIPE, text=True, check=False)
    if result.returncode not in (0, 1) or not result.stdout:
        return 2
    report = json.loads(result.stdout)
    print(result.stdout, end="")
    decision = report["decision"]
    if "endpoints" in report:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"decision={decision}", file=output)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            print(f"### HTTP Release Gate · {decision.upper()}\n", file=summary)
            print("| Endpoint | Decision | Success | p95 (ms) | Explanation |", file=summary)
            print("| --- | --- | ---: | ---: | --- |", file=summary)
            for index, row in enumerate(report["endpoints"], 1):
                label = row.get("name") or str(index)
                pct_str = "Skipped" if row["success_pct"] is None else f"{row['success_pct']}%"
                p95_str = "Skipped" if row["p95_ms"] is None else f"{row['p95_ms']:.2f}"
                print(f"| {label} | {row['decision']} | {pct_str} | "
                      f"{p95_str} | {row['explanation']} |", file=summary)
        return result.returncode
    pct = report["success_pct"]
    success = "Skipped" if pct is None else f"{pct:g}%"
    passed = report["outcomes"].get("ok", 0)
    p95 = report["p95_ms"]
    error_pct = report["error_pct"]
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"decision={decision}", file=output)
        print(f"success-pct={pct if pct is not None else ''}", file=output)
        print(f"p95-ms={p95 if p95 is not None else ''}", file=output)
        print(f"error-pct={error_pct if error_pct is not None else ''}", file=output)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print(f"### HTTP Release Gate · {decision.upper()}\n", file=summary)
        print(report["explanation"] + "\n", file=summary)
        measured = "Skipped" if p95 is None else f"{p95:.2f} ms"
        limit = f"{report['max_p95_ms']} ms" if report["max_p95_ms"] else "Off"
        errors = "Skipped" if error_pct is None else f"{error_pct:g}%"
        print("| Readiness | Successful | Success | Required | Errors | p95 | Limit |", file=summary)
        print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |", file=summary)
        print(f"| {report['ready']} | {passed}/{report['samples']} | {success} | "
              f"{report['minimum_pct']}% | {errors} | {measured} | {limit} |", file=summary)
        if "baseline" in report:
            ref = report["baseline"]
            rate = "skipped" if ref["success_pct"] is None else f"{ref['success_pct']:g}%"
            print(f"\nBaseline {ref['decision']} ({rate}). "
                  f"Allowed drop {report['max_drop_pp']} percentage points.", file=summary)
        failures = [f"{count} × `{key}`" for key, count in report["outcomes"].items() if key != "ok"]
        if failures:
            print("\n" + ", ".join(failures), file=summary)
        if report.get("drift"):
            print("\n**Shape drift:**\n" + "\n".join(f"- `{line}`" for line in report["drift"]), file=summary)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
