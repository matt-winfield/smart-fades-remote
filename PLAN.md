# Plan: Smart Fades with remote analysis backends (proof of concept)

Goal: run Smart Fades analysis on a local machine (the default, same as today) or a remote worker (mini PC, Cloudflare or AWS), keeping Music Assistant on the Pi. We change only the Smart Fades plugin folder, never the rest of Music Assistant. Nothing is built until this plan is agreed.

## Design
- Split Smart Fades into the existing plugin plus an `AnalysisBackend` abstraction with three methods: `is_available()`, `analyze(track audio, metadata)` and `describe()`.
- `LocalBackend`: today's code. The hardware check (RAM, cores, AVX2/NEON) moves out of plugin setup into its `is_available()`, and it is the only thing that loads torch and the models.
- `RemoteBackend`: `is_available()` checks the worker is reachable, healthy, authorised and compatible (cached for a few minutes, rechecked after any failure). `analyze()` uploads the track as compressed audio and returns the result.
- Plugin setup always succeeds, so the settings always show (this fixes the "can't pick remote on the Pi" problem). A status line in the settings shows the backend's `is_available()` reason.
- Settings: Processing = Local (default) / Remote, plus worker URL and token. Local mode keeps today's behaviour and its default.
- When the backend is unavailable, the plugin declines the session and you get a normal crossfade. The track is not marked as permanently failed (no failure row that would stop it being analysed again), so it is retried later.
- Every unavailability is logged with the reason (unreachable, timeout, auth rejected, unhealthy, incompatible version, invalid result) and which track was skipped. The log level changes, with no repeated spam: a warning when the backend goes from available to unavailable, debug for each skipped track, and info when it recovers.
- The current backend state and its last error stay visible in the settings status line.
- Remote mode reads the track's decoded audio from the same playback buffer local analysis uses (no extra download). For downloaded sources like YouTube Music, Music Assistant fills that buffer far faster than real time, so the whole track is usually there within seconds. Remote mode then uploads it once and the worker returns a result about a minute later, normally before the track ends.

## Compatibility (detect breakage without making upgrades painful)
- The worker's `/info` reports: its API protocol version, the Smart Fades `analysis_version` it produces, its model file hashes, and the Music Assistant version it was built from (shown for information only).
- The plugin accepts a worker when the protocol's major version matches and its `analysis_version` equals what the installed Smart Fades expects. A Music Assistant or Home Assistant upgrade that doesn't change `analysis_version` keeps working with the old worker.
- Every result is validated against the installed `AudioAnalysisData` model before it is saved. If it is missing a required field it is rejected, and the backend is marked incompatible with a clear reason.
- When incompatible, the plugin falls back to normal crossfades with a visible warning; playback never breaks. Upgrading the worker is a rebuild from the same source.
- The worker and the plugin are built from one repo at the same commit, pinned to a Music Assistant release, so they can't drift silently.

## Phase 1: match existing behaviour, remotely
1. A repo holding the patched `providers/smart_fades` folder, the worker service and the deploy files.
2. Refactor into `LocalBackend` with no behaviour change; prove it with the existing upstream Smart Fades tests.
3. Worker: a small HTTP service (`/info`, `/analyze`, token auth) wrapping the same analysis code, packaged as one container image.
4. `RemoteBackend` with the availability, compatibility and fallback rules above.
5. Deploy targets: Docker on the Mac (stand-in for the mini PC), then a Cloudflare Container behind a Worker. AWS Lambda (audio via S3, because of its 6 MB request limit) is optional, later.
6. A local Home Assistant app built FROM the pinned official Music Assistant image, with only the Smart Fades folder swapped in. Back up first and keep the official app around to switch back.
7. Measure: results match local analysis on the same tracks, per-track time and cost on each backend, no change in Pi memory.
8. Known limit to record: Music Assistant's nightly background scan only covers local files, so YouTube Music tracks are only analysed when they play. Phase 1 therefore smart-fades only between tracks that have both played before.

## Phase 2: analyse the next queued track ahead of time
- Why: a smart fade needs both tracks analysed. Music Assistant fetches the next track's stream details when the current one starts, but deliberately waits to start its audio buffer until the current track nears its end, which is too late for analysis.
- How: start the next item's buffer early using Music Assistant's own buffer API, `streams.audio.get_audio_buffer(next_item, reason="smart_fades_lookahead")`, once its stream details are loaded (and again whenever the next item changes).
- One download, no extra load: the buffer is attached to the item's stream details, and playback reuses a valid existing buffer, so the track is downloaded once and played from that buffer.
- Analysis comes free: Music Assistant attaches analysis to every new buffer automatically, so our remote backend reads it, uploads it and has the result back before the transition.
- Where it lives: the Smart Fades plugin listens for queue updates and makes the call itself, so Music Assistant's queue code stays untouched and our version is still one folder.
- Uses existing safeguards: Music Assistant already treats an early next-track buffer as a "prewarm". It gives up the prewarm when a skip needs the provider's stream slot (YouTube Music allows 3) and drops buffers for items that leave the queue.
- Feature-detect the internal APIs we rely on. If one changes in an upgrade, disable look-ahead with a logged reason and carry on with phase 1 behaviour.
- To measure on the Pi: extra memory from holding the next track's decoded audio during the whole current track (estimated around 50–100 MB). Also check whether an unread buffer is released after Music Assistant's 5-minute inactivity timeout on long tracks, which would fall back to a second download.
- Skip sources with no duration, and radio and live sources. Look-ahead only runs with a remote backend, so local mode is unchanged.

## Phase 3: viability review and next steps
- Track the effort of rebasing our folder across two or three Music Assistant releases, with a small script that diffs upstream Smart Fades against our base.
- Decide whether to keep it, drop it, or write the feature request discussion in your own words, with the proof-of-concept results as evidence.

## Decisions
- Cloud: Cloudflare first, reusing the existing Cloudflare and Pulumi setup in ~/dev/infrastructure. AWS comes later, if at all.
- Repo: ~/dev/smart-fades-remote, pushed to a private GitHub repo at first, and made public only if the proof of concept proves viable and worth sharing.
- Scope of our version: only the Smart Fades plugin folder (plus the worker and deploy files), never a fork of all of Music Assistant.
