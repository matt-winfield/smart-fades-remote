#!/usr/bin/env bash
# Check that the Pi app and the Cloudflare worker both run the current pull request branch.
# usage: check-drift.sh user@host https://worker.example
set -euo pipefail
cd "$(dirname "$0")/.."
target=${1:?usage: check-drift.sh user@host worker-url}
worker=${2:?usage: check-drift.sh user@host worker-url}
branch=${SMART_FADES_BRANCH:-smart-fades-remote-analysis}
git fetch -q origin "$branch"
tip=$(git rev-parse FETCH_HEAD)
app=$(ssh -o BatchMode=yes "$target" 'bash -lc "ha apps info local_music_assistant_sf --raw-json"' \
  | jq -r '.data.version')
token=$(cat ~/.config/smart-fades-remote/token)
deployed=$(curl -sf -H "Authorization: Bearer ${token}" "${worker%/}/v1/info" | jq -r '.code_commit')
echo "branch ${tip:0:9} | Pi app ${app} | worker ${deployed:0:9}"
[[ "$app" == *"-pr.${tip:0:9}" && "$deployed" == "$tip" ]] && echo "no drift" || {
  echo "DRIFT: redeploy with scripts/deploy-ha-app.sh and scripts/deploy-worker.sh" >&2
  exit 1
}
