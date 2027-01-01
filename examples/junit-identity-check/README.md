# Reproduce a JUnit testcase identity collision

HTTP Release Gate's native JUnit output is an artifact; the release decision and CLI exit code remain authoritative. Two different endpoints with the same explicit `name` can produce the same `(classname, name)` testcase identity, even when their HTTP outcomes differ. A downstream report consumer that relies on these identities could conflate their results. Prefer distinct endpoint names when exporting JUnit.

This local synthetic comparison runs the actual gate and an independent offline checker (required for this demo, optional for production), [JUnit Collision Check](https://github.com/sunxiuguo/junit-collision-check/tree/129ea0954d80b022182406b49dab8d87c79f3a6a), against a temporary loopback service. It returns 200 for `/healthy` and 503 for `/failure`. No hosted CI, real customer data, external HTTP calls or production service is involved, and no production dependency is added. The demo does not fetch code or install packages.

## Run from a reviewed checkout

Use HTTP Release Gate from this repository, Python 3.12 or newer with Expat >= 2.6, and PyYAML (tested Linux CPython 3.12.16 / PyYAML 6.0.3). Review the independent checker source before running it. Pin its exact commit, rather than a moving branch:

```sh
# In a separate temporary working directory, clone and inspect the checker.
git clone https://github.com/sunxiuguo/junit-collision-check.git
cd junit-collision-check
git checkout 129ea0954d80b022182406b49dab8d87c79f3a6a
# Review the checkout, then switch back to the HTTP Release Gate checkout:
cd /absolute/path/to/HTTP-Release-Gate
python examples/junit-identity-check/demo.py --checker /absolute/path/to/junit-collision-check
```

The gate's PyYAML dependency must already be installed in the Python environment; see [setup](../../CONTRIBUTING.md). The demo requires a clean checker checkout at the pinned commit, creates a new temporary directory for YAML/XML, and cleans it up on exit. The server binds only `127.0.0.1` on an OS-assigned port. Neither the gate nor the checker is replaced by a mock.

## Expected result

```text
duplicate: gate=1 (block), identity=1 (issues), unique=1, collisions=1
distinct: gate=1 (block), identity=0 (clean), unique=2, collisions=0
```

In the first run both endpoint names are `check` and the native XML contains a passed and a failed testcase with identical identities. The checker reports `CONFLICTING_OUTCOMES` and one potential hidden-failure group. In the second run only the failed endpoint name is changed to `check-fail`; the native XML has two distinct identities, and the checker reports no collision. It does not change either XML file.

**The gate exits 1 in both cases. A clean identity check does not mean a passing release gate.** The demo itself exits 0 only when all expected observations hold; a mismatch exits nonzero. This example neither reconciles JSON/XML completeness nor changes endpoint validation or the release decision. It is a local synthetic reproduction contributed in [#166](https://github.com/ppsudipta/HTTP-Release-Gate/issues/166), not a deployment, endorsement or actual downstream adoption claim.
