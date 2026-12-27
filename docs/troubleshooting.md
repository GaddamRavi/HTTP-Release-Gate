# Troubleshooting

## `http-release-gate: command not found`

If `pipx install http-release-gate` succeeded but your shell cannot find `http-release-gate`:

1. Add pipx's binary directory to your `PATH` and open a new terminal:
   ```sh
   pipx ensurepath
   ```
2. Or run the module directly with Python 3.10+:
   ```sh
   python3 -m http_release_gate --demo healthy
   ```
3. Or download the standalone archive `release-check.pyz` from [GitHub Releases](https://github.com/ppsudipta/HTTP-Release-Gate/releases) and run:
   ```sh
   python3 release-check.pyz --demo healthy
   ```

## `pipx: command not found`

Install `pipx` first, or use `pip` / the standalone `.pyz` archive:

- **macOS (Homebrew)**: `brew install pipx && pipx ensurepath`
- **Linux / pip**: `python3 -m pip install --user pipx && python3 -m pipx ensurepath`
- **No pipx**: `python3 -m pip install --user http-release-gate` or run `python3 release-check.pyz`

## `Could not connect to port ... Is your app running?`

The gate only connects to `127.0.0.1` on the configured port. Common causes:

- **The app hasn't started yet**: In CI, wait for startup or pass `--ready-retries 5 --ready-retry-delay-ms 500`.
- **Wrong bind address**: Make sure your server listens on `127.0.0.1` (or `0.0.0.0`), not a remote host.
- **Docker**: Run the gate in the app's network namespace with `--network container:<app-container-name>`.
- **Port mismatch**: Verify the `--port` (or `port:` in YAML) matches the port your server printed.

## Login-protected `/ready` route

Readiness probes (`--ready`) intentionally **never** send `Authorization` headers so credentials are only sent to the work route.

If your `/ready` endpoint returns `401` or `403` without a token, skip the separate readiness probe by using `--route` instead of `--ready` and `--work`:

```sh
http-release-gate --port 8001 --route /api/products --auth-env API_AUTH
```
