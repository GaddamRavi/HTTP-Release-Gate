# Validate gate.yml before committing

This optional local hook checks the policy without starting your application or writing reports. Install [pre-commit](https://pre-commit.com/#install) and put `http-release-gate` on your PATH. The hook uses the installed CLI.

Copy [the hook configuration](.pre-commit-config.yaml) to `.pre-commit-config.yaml` in your repository root. If you already use pre-commit, append the `repo: local` entry under your existing `repos:` key instead. For this walkthrough, save a copy of the [starter policy](../starter-gate.yml) as `gate.yml` in a fresh Git repository.

From that repository root, run:

```sh
pre-commit install
pre-commit run validate-gate --files gate.yml -v
```

The hook passes and prints `Valid policy. Endpoints: 2. No requests sent.`

In the last endpoint of `gate.yml`, change `max-p95-ms` to `max-p95-mss` and rerun the second command. The hook fails with CLI exit code 2:

```text
http-release-gate: error: endpoint 2: unsupported endpoint field (check max-p95-ms)
```

Correct the typo. To check the filter, create a Markdown file and run:

```sh
echo '# Notes' > notes.md
pre-commit run validate-gate --files notes.md
```

The hook reports `Skipped`. The anchored filter matches only the root `gate.yml`, so `docs/gate.yml` also skips the hook. The entry already supplies the policy path. Setting `pass_filenames: false` prevents pre-commit from appending it a second time.
