# CI and Kubernetes examples

Start with the [offline checkout example](../docs/policy-review.md) for k6 replay and native YAML policy review.

For GitHub Actions, copy [this complete workflow](github-actions.yml). To review a change of the policy itself in a pull request, see [this example](github-policy-review.yml), which expects the proposed v1.2.0 release with `--markdown`; wait until that release is published before copying it. The fixed v1.1.0 offline GitLab example is described below. To reproduce a latency failure locally, try the [Node.js example](node/README.md).

For GitLab and Jenkins, download the [standalone Python app](https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v1.1.0) and verify it against SHA256SUMS. Place it at the workspace root. Start your candidate **in the same runner network namespace** and wait for startup before invoking the gate. Adapt the port, safe GET routes and limits to your service. Both examples block promotion on a failed check and retain the HTML and JSON reports.

- **GitLab** — Merge the [job](gitlab-ci.yml) into a pipeline with a test stage. Supply a project-specific `before_script` that starts your service. A separate service container usually cannot be reached on loopback. The result is also in the **Tests** tab of the pipeline and in the merge request, by the [JUnit report](https://docs.gitlab.com/ci/testing/unit_test_reports/) of the job. The exit code decides whether the job fails, not that report.
- **Jenkins** — Add the [stage](Jenkinsfile) after startup on the same Unix agent with Python 3.10+. It needs the plugins [Pipeline](https://plugins.jenkins.io/workflow-aggregator/) and [JUnit](https://plugins.jenkins.io/junit/), which adds the result to the **Test Result** of the build. The exit code decides whether the build fails: a blocked check stays a failure, never only unstable.
- **Docker** — See the [container instructions](../docs/usage.md#docker).

## Review a policy change in a GitLab merge request

[This job](gitlab-policy-review.yml) compares `gate.yml` of a merge request with the one of its target branch. It is separate from the live check above: it starts nothing, sends no request and approves no deployment. Merge it into a pipeline with a test stage. It is for a policy with one GET endpoint and response-time and success limits, see [what 1.1.0 can review](https://github.com/ppsudipta/HTTP-Release-Gate/blob/v1.1.0/docs/policy-review.md).

| Exit code | Meaning | In GitLab |
| --- | --- | --- |
| 0 | No relaxation found by a bounded search | Passed |
| 1 | A case that only the new policy accepts | Passed with a warning, or failed without `allow_failure` |
| 2 or another | No review: an invalid or unsupported policy, no `gate.yml` in one of the commits, or a failed setup | Failed |

The result is the artifact `policy-review.json`, also after a finding. It holds limits and made-up measurements, never a route, a header or a k6 record. After exit 2 it is empty.

**What it trusts.** The job installs a fixed release and reads both policies out of Git as data. The base is the commit of the target branch that the merge request starts from, or the target branch itself in a merged results pipeline. Nothing of the merge request is executed, and the job needs no secret and no token. But GitLab takes `.gitlab-ci.yml` from the source branch, so a merge request can also change or remove the job. Require an approval for that file with [Code Owners](https://docs.gitlab.com/user/project/codeowners/), or enforce the job from outside the project with a [pipeline execution policy](https://docs.gitlab.com/user/application_security/policies/pipeline_execution_policies/). Those need a paid tier.

Try the command of the job from the root of this repository. The first change is a finding (exit 1), the same change the other way round is stricter (exit 0), and no change at all exits 0 too:

```sh
d=examples/policy-review
http-release-gate review gate "$d/base.yml" "$d/change.yml" --json
http-release-gate review gate "$d/change.yml" "$d/base.yml" --json
http-release-gate review gate "$d/base.yml" "$d/base.yml" --json
```

A test runs the script of the job in a temporary Git repository. It does not replace a pipeline of your own project: this repository has no GitLab CI.

## Share an example from your CI workflow

Tried HTTP Release Gate? Contribute a [sanitized screenshot or reproducible CI result](https://github.com/ppsudipta/HTTP-Release-Gate/issues/166). State the version, observed and expected decision, and whether this is a local fixture or an authorized project. Only share material you have permission to publish; exclude credentials, private URLs and raw production evidence. Proposed governance integrations are listed in the [roadmap](../ROADMAP.md#planned-feature-backlog), not in the live examples.

## Check a Kubernetes deployment

Use an existing disposable test namespace and explicit context. The wrapper needs kubectl and access to observe the deployment, select its pods and port-forward. It never applies a manifest or changes a deployment.

```sh
python3 examples/check_deployment.py --context kind-demo --namespace demo \
  --deployment shop --container-port 8080 --ready /health --work /api/products \
  --require-key products --max-p95-ms 350
```

The script waits for rollout status, opens an ephemeral loopback port to one selected pod, runs the check and closes the tunnel. Diagnostics go to stderr and the check report goes to stdout. Exit 2 also covers setup or timeout failures. Set a job timeout of at least three minutes.

A passing result covers one pod. It does not test the Ingress, load balancer, TLS termination, traffic distribution or every replica. For a busy deployment, coordinate rollouts so a second revision cannot replace the candidate between checks. Use only safe GET routes.

Run `python3 -m unittest discover -s tests -v` from the root to exercise the wrapper with a simulated kubectl command and real local HTTP requests.

## Verify the Kubernetes integration

Open an [HTTP Release Gate workflow run](https://github.com/ppsudipta/HTTP-Release-Gate/actions/workflows/release-reliability-tests.yml) on main. The `kubernetes-gate` job runs the wrapper against a [one-pod deployment](../tests/kind/deployment.yaml) in an ephemeral kind cluster. The product API binds only to loopback in that pod. Each route has the same 250 ms p95 ceiling and requires the `products` JSON key.

| Request path | Expected valid responses | Expected decision |
| --- | --- | --- |
| `/work` | 20/20 | Pass |
| `/slow` | 20/20 | Block on latency |
| `/login` | 0/20 | Block on invalid JSON |

The [test harness](../tests/kind/verify.py) checks readiness, response counts, the reason for a block and the process exit code. The GitHub job summary shows measured p95 values. Its `kubernetes-gate` artifact holds the individual reports. The workflow creates its own fixture and cluster. You only need the wrapper to check an existing deployment.
