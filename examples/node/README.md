# See a release blocked by latency alone

This optional example needs Node.js and Python 3. It uses only built-in
modules. Run both terminals from the repository root.

In the first terminal, start the local server and leave it running.

```sh
node examples/node/server.js
```

In the second terminal, replace `41885` with the port printed by the server.

```sh
python3 release_check.py --port 41885 --work /products --require-key products --samples 20 --min-pct 100 --max-p95-ms 250
python3 release_check.py --port 41885 --work /slow --require-key products --samples 20 --min-pct 100 --max-p95-ms 250
```

Both checks start with `/ready` and should get 20 valid HTTP 200 responses
containing `{"products":[]}` from the work route. The first command should
exit 0. The second should exit 1 because `/slow` waits 400 ms before sending
the same body, putting the 95th percentile above the 250 ms limit.

Press Ctrl+C in the first terminal to stop the server.
