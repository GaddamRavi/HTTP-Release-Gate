#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
project="hrg-example-$$"
compose_gate() {
  docker compose -p "$project" -f compose.yml "$@"
}
trap 'compose_gate down --remove-orphans' EXIT
compose_gate build gate
compose_gate up -d --wait --wait-timeout 60 api
compose_gate run --rm gate --port 18887 --route /work --require-key products --format text
status=0
compose_gate run --rm gate --port 18887 --route /work --require-key products --min-items 1 --format text || status=$?
test "$status" = 1
