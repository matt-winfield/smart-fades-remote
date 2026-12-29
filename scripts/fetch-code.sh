#!/usr/bin/env bash
# Put the Smart Fades code of the upstream pull request branch in .build/, exactly as it is
# on the branch: the provider folder, the worker Dockerfile, and the branch's compiled English
# texts for Smart Fades (built-in providers take their texts from translations/en.json, not
# their strings.json). Nothing here changes them.
# Prints the commit, which the deploy scripts record so drift can be checked.
set -euo pipefail
cd "$(dirname "$0")/.."
branch=${SMART_FADES_BRANCH:-smart-fades-remote-analysis}
git fetch -q origin "$branch"
commit=$(git rev-parse FETCH_HEAD)
rm -rf .build
mkdir -p .build
git archive "$commit" music_assistant/providers/smart_fades Dockerfile.smart-fades-worker \
  | tar -x -C .build
mv .build/music_assistant/providers/smart_fades .build/smart_fades
rm -rf .build/music_assistant
git show "$commit:music_assistant/translations/en.json" \
  | jq 'with_entries(select(.key | startswith("provider.smart_fades.")))' \
  > .build/smart_fades.en.json
echo "$commit" > .build/COMMIT
echo "$commit"
