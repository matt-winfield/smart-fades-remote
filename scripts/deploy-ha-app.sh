#!/usr/bin/env bash
# Copy the Home Assistant app, with the pull request branch's Smart Fades folder, to the Pi.
# Its version records the branch commit. Then update the app on the Pi to build it:
#   ha apps update local_music_assistant_sf
set -euo pipefail
cd "$(dirname "$0")/.."
target=${1:?usage: deploy-ha-app.sh user@host}
commit=$(scripts/fetch-code.sh)
version="$(cat SERVER_VERSION)-pr.${commit:0:9}"
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
cp -R ha-app "$stage/music_assistant_sf"
cp -R .build/smart_fades "$stage/music_assistant_sf/smart_fades"
cp .build/smart_fades.en.json "$stage/music_assistant_sf/"
# version: the branch commit; base image: SERVER_VERSION
sed -i.bak "s/^version: .*/version: ${version}/" "$stage/music_assistant_sf/config.yaml"
sed -i.bak -E "s#(music-assistant/server:)[0-9][^ ]*#\1$(cat SERVER_VERSION)#" \
  "$stage/music_assistant_sf/build.yaml" "$stage/music_assistant_sf/Dockerfile"
rm "$stage"/music_assistant_sf/*.bak
tar -C "$stage" -czf - music_assistant_sf | ssh -o BatchMode=yes "$target" \
  'sudo -n mkdir -p /addons && sudo -n rm -rf /addons/music_assistant_sf && sudo -n tar -xzf - -C /addons'
echo "copied app version ${version}"
