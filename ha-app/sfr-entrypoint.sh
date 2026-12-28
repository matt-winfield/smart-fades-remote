#!/bin/sh
# Imports the official Music Assistant app's data once, from a backup named by the
# migrate_backup option, then starts Music Assistant exactly as the official image does.
set -eu
MARKER=/data/.sfr-migrated
SOURCE_APP=d5369777_music_assistant

if [ ! -e "$MARKER" ] && [ ! -e /data/library.db ]; then
    slug=$(python3 -c 'import json; print(json.load(open("/data/options.json")).get("migrate_backup") or "")' 2>/dev/null || true)
    if [ -n "$slug" ] && [ -f "/backup/$slug.tar" ]; then
        echo "[sfr] importing ${SOURCE_APP} data from backup $slug"
        tmp=$(mktemp -d)
        # the member is stored with or without a leading ./ depending on the Supervisor version
        tar -xf "/backup/$slug.tar" -C "$tmp" "${SOURCE_APP}.tar.gz" 2>/dev/null \
            || tar -xf "/backup/$slug.tar" -C "$tmp" "./${SOURCE_APP}.tar.gz"
        mkdir "$tmp/app"
        tar -xzf "$tmp/${SOURCE_APP}.tar.gz" -C "$tmp/app"
        # options.json belongs to this app (written by the Supervisor), so keep ours
        rm -f "$tmp/app/data/options.json"
        cp -a "$tmp/app/data/." /data/
        rm -rf "$tmp"
        date -u +%FT%TZ > "$MARKER"
        echo "[sfr] import done"
    elif [ -n "$slug" ]; then
        echo "[sfr] backup $slug not found in /backup; starting with empty data" >&2
    fi
fi

exec /usr/local/bin/entrypoint.sh "$@"
