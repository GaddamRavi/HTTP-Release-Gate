# Check a Docker Compose service

Run `bash examples/compose/verify.sh` from the repository root with Docker Compose v2. The script builds the checker, waits for the sample API to become healthy and runs two checks. It removes the project on exit.

The checker uses `network_mode: service:api` so it can reach the API at 127.0.0.1 inside the shared network namespace. The sample API uses an isolated network and publishes no ports. Both checks receive HTTP 200 with an empty products array. Checking the key passes. Requiring one product blocks the second check with exit 1.

For your own app, set the service name, internal port, routes and health check to match the service under test.
