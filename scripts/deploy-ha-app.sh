#!/usr/bin/env bash
# Copy the local Home Assistant app (with this repo's smart_fades folder) to the HA host's
# /addons/music_assistant_sf. Usage: scripts/deploy-ha-app.sh user@host
set -euo pipefail
cd "$(dirname "$0")/.."
target=${1:?usage: deploy-ha-app.sh user@host}
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp -R ha-app "$stage/music_assistant_sf"
rsync -a --exclude __pycache__ smart_fades/ "$stage/music_assistant_sf/smart_fades/"
tar -C "$stage" -czf - music_assistant_sf | ssh -o BatchMode=yes "$target" \
  'sudo -n mkdir -p /addons && sudo -n rm -rf /addons/music_assistant_sf && sudo -n tar -xzf - -C /addons && sudo -n ls /addons/music_assistant_sf'
