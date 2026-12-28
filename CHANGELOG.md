# Changelog

Notable changes to HTTP Release Gate.

## 0.8.0 (unreleased)

- Try a policy with `--report-only` or the Action's `enforce: 'false'`. A block warns and exits 0. Invalid settings and report errors still fail.
- Check JSON array lengths with `min-items` and `max-items` in the CLI, YAML and Action. Thanks to @Djekia for [#86](https://github.com/ppsudipta/HTTP-Release-Gate/pull/86).
- Set bounded GET concurrency, p99 limits and fractional error budgets in the CLI and Action.
- Configure expected status, keep-alive and readiness retries directly in the Action. Non-default readiness retry settings now require two-route mode.
- See failed request counts, observed array lengths and troubleshooting suggestions without recording response bodies.

## [0.7.1] - 2026-12-28

### Changed
- PyPI preview is hosted directly.

## [0.7.0] - 2026-12-28

### Added
- Response shape drift checks: `--save-shape`, `--check-shape` and `--ignore-field`, also available in the Action.
- HEAD probes.
- Markdown reports with `--format markdown`.
- Nested JSON keys, expected status codes, keep-alive and readiness retries.
- Suite HTML reports and names.
- Friendlier connection errors, a starter config, a troubleshooting guide and a FastAPI example.

## [0.6.0] - 2026-12-27

### Added
- Multi-endpoint YAML policies, typed JSON assertions and JUnit reports.
- Laravel API example.

### Fixed
- Required-key checks reject non-standard JSON constants.

## [0.5.1] - 2026-12-27

### Changed
- Repository renamed to `HTTP-Release-Gate`. Update `uses:` lines to the new name.

## [0.5.0] - 2026-12-27

### Added
- One-route checks, HTTPS and JSON POST.
- Node.js example of a release blocked by latency.

## [0.4.1] - 2026-12-27

### Changed
- Action named and its inputs documented.
- Verified against a Kubernetes pod.

## [0.4.0] - 2026-12-27

### Added
- p95 latency gate.

## [0.3.0] - 2026-12-27

### Added
- Build comparisons, a portable download and a CI Action.

## [0.2.0] - 2026-12-27

### Added
- Local HTTP smoke test for CI.

## [0.1.0] - 2026-12-19

### Added
- First release: architecture, decision records and dependency checks.

[0.7.1]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.7.1
[0.7.0]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.7.0
[0.6.0]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.6.0
[0.5.1]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.5.1
[0.5.0]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.5.0
[0.4.1]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.4.1
[0.4.0]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.4.0
[0.3.0]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.3.0
[0.2.0]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.2.0
[0.1.0]: https://github.com/ppsudipta/HTTP-Release-Gate/releases/tag/v0.1.0
