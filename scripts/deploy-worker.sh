#!/usr/bin/env bash
# Build and deploy the Cloudflare worker from the pull request branch:
# 1. the server image of SERVER_VERSION with the branch's Smart Fades folder (server/Dockerfile),
# 2. the info the Worker answers /v1/info with, read from that image's own worker,
# 3. wrangler deploy, which builds the branch's Dockerfile.smart-fades-worker FROM step 1.
set -euo pipefail
cd "$(dirname "$0")/.."
commit=$(scripts/fetch-code.sh)
version=$(cat SERVER_VERSION)
docker build -q --platform linux/amd64 -f server/Dockerfile \
  --build-arg SERVER_IMAGE="ghcr.io/music-assistant/server:${version}" \
  -t smart-fades-server:deploy .build >/dev/null

# /v1/info, as the branch's worker answers it, plus the commit it was built from
name=sfr-info-$$
docker run -d --rm --name "$name" --platform linux/amd64 -p 127.0.0.1:18080:8080 \
  -e SMART_FADES_WORKER_TOKEN=info --entrypoint /app/venv/bin/python \
  smart-fades-server:deploy -m music_assistant.providers.smart_fades.worker >/dev/null
trap 'docker rm -f "$name" >/dev/null 2>&1 || true' EXIT
for _ in $(seq 1 60); do
  info=$(curl -sf -H "Authorization: Bearer info" http://127.0.0.1:18080/v1/info) && break
  sleep 1
done
echo "$info" | jq --arg commit "$commit" '. + {code_commit: $commit}' \
  > cloudflare/src/worker-info.generated.json
cat cloudflare/src/worker-info.generated.json

cd cloudflare
[ -d node_modules ] || { echo "run pnpm install in cloudflare/ first" >&2; exit 1; }
pnpm typecheck && pnpm lint
npx wrangler deploy
