# Choosing a p95 latency budget

The gate measures each sequential work request, including failed attempts. Readiness is excluded. For an HTTP 200 response the time includes reading the bounded body and any JSON validation. For other HTTP statuses it stops at the headers.

Sort the durations from fastest to slowest and take the one-based rank `ceil(0.95 × N)`. The gate blocks when that duration is **greater than** `--max-p95-ms`. Equality passes the latency check. The comparison uses the measured duration before display rounding. The success threshold still applies independently.

## Worked synthetic example

Assume all work requests succeed and the budget is 250 ms. The following durations are synthetic, in milliseconds.

| Sample | Sorted durations | Rank | p95 | Latency decision |
| --- | --- | --- | --- | --- |
| 10 | Nine at 100, one at 300 | `ceil(9.5) = 10` | 300 ms | Block |
| 20 | Nineteen at 100, one at 300 | `ceil(19) = 19` | 100 ms | Pass |
| 20 | Eighteen at 100, one at 250, one at 300 | `ceil(19) = 19` | 250 ms | Pass |
| 20 | Eighteen at 100, one at 251, one at 300 | `ceil(19) = 19` | 251 ms | Block |

With 10 samples p95 is the maximum. With 20 samples the slowest request is above the selected rank. A single slow request can therefore change the 10-sample decision while leaving the 20-sample p95 unchanged.

Run the deterministic checks against the same `check` function used by the CLI from the repository root.

```sh
python3 -m unittest discover -s tests -p test_latency_budget_example.py -v
```

For a live local service, inspect the actual measured durations with the CLI. The following command assumes a repeatable work endpoint on port 8001.

```sh
python3 release_check.py --port 8001 --ready /health --work /api/products \
  --require-key products --samples 20 --min-pct 95 --max-p95-ms 250 --format json
```

The JSON includes `durations_ms` in request order, `p95_ms`, and `latency_exceeded`. Exit 0 means the check passed, 1 means it blocked, and 2 means configuration or report creation failed. Live timings will vary.

## Choose a repeatable baseline

Start with a known-good build on the same runner type and under comparable load. Use the same route, payload, validation, timeout and sample count for each run. Warm up the service consistently before collecting several independent runs. Record each run’s p95 and success rate, then choose a limit that allows normal variation while still catching a slowdown meaningful to your service. Recheck it when the environment changes.

Use `--baseline-port` to check a known-good service alongside a candidate when both are available. The gate applies the absolute p95 budget to both builds. `--max-drop-pp` controls the allowed drop in **success rate**, and does not set a relative latency threshold. The builds are sampled sequentially, so shared load can affect the comparison. Use a dedicated load test for capacity or tail-latency estimates.
