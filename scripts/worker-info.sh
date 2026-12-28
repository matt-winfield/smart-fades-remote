#!/usr/bin/env bash
# Build the worker image for Cloudflare (linux/amd64) and write what it reports about itself
# to cloudflare/src/worker-info.generated.json, which the Cloudflare Worker serves at /v1/info.
set -euo pipefail
cd "$(dirname "$0")/.."
docker build --platform linux/amd64 -q -f worker/Dockerfile -t smart-fades-worker:amd64 . >/dev/null
docker run --rm --platform linux/amd64 -e SFR_PRINT_INFO=1 smart-fades-worker:amd64 \
  | tail -1 > cloudflare/src/worker-info.generated.json
cat cloudflare/src/worker-info.generated.json
