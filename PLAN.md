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

### Phase 2 status (2026-12-28): done
- `smart_fades/lookahead.py`, on by default in remote mode ("Analyze the next track ahead"). Every 10 s, for each queue that is playing with smart crossfade, it calls `player_queues.prepare_next_audio_buffer` once the current track is 15 s in and the next track has no analysis at the current version. It then calls `buffer.is_valid()` on each poll, which keeps an unread buffer from hitting the 5-minute inactivity timeout before the fade.
- Feature detection: the six Music Assistant methods it uses are checked by name and parameters at start; if any is missing, look-ahead stays off with a warning.
- Every time the reason it does nothing for a queue changes, it logs that reason at debug level.
- Findings:
  - YouTube Music marks every stream `is_realtime`, because delivery is throttled. For such sources Music Assistant already prepares the next track once the current one is fully buffered, which covers tracks shorter than the 300 s buffer.
  - Look-ahead adds the rest: tracks longer than the buffer, and non-realtime sources such as local files.
  - `is_realtime` does not mean live; live and radio sources are excluded by media type and duration.
- Verified on the Downstairs group:
  - The first fade into a never-analysed track was a SmartCrossFade.
  - The prepared buffer was reused: one "Started media stream" per track.
  - Look-ahead prepared the next track 22 s into a 394 s track.
- Limitation, the same upstream: a seek restarts the outgoing track's buffer, so a track seeked into is not analysed on that play, and its fade falls back to standard.
- Memory not yet measured under load. Music Assistant idles at about 300 MiB; the extra held buffer is about 30–65 MB for a 3-minute track.

## Phase 3: viability review and next steps
- Track the effort of rebasing our folder across two or three Music Assistant releases, with a small script that diffs upstream Smart Fades against our base.
- Decide whether to keep it, drop it, or write the feature request discussion in your own words, with the proof-of-concept results as evidence.

### Phase 3 result (2026-12-29): keep it
- Decision: keep the remote version; no upstream feature request for now.
- Back-test: `scripts/upstream_check.py` compared all 33 release steps from 2.9.0 (Smart Fades' first release, June 2026) to 2.11.3. It reads each release from git and checks every Music Assistant name and signature this repo uses.
- 23 of 33 steps needed nothing but the base-image bump.
- 9 steps changed upstream Smart Fades files. These are re-copied mechanically, except our rewritten `__init__.py`, which changed 6 times; those diffs were small, 5 to 40 lines.
- `analysis_version` changed once (2.10.0), which means a worker rebuild.
- Changes to things our code calls clustered in the plugin's first weeks (2.9.1–2.9.5) and in two feature releases:
  - 2.10.5: `prepare_next_audio_buffer` gained `queue_item_id`; feature detection would have turned look-ahead off rather than breaking.
  - 2.11.0: the base class gained `abort`, `running_loudness` and `report_stream_metadata`. The facade must forward any new base-class hook to the local backend, or local mode silently diverges. The checker flags these as "new: AudioAnalysisProvider.…".
- 2.11.1 → 2.11.3: no changes to Smart Fades or the analysis base, so the update is only a version bump.

### Field data (2026-12-29, about an hour of real listening on Downstairs)
- Memory:
  - Music Assistant used 570–620 MiB while playing with look-ahead (7 samples over 6 minutes), against about 300 MiB idle.
  - The Pi kept 1.39–1.47 GB available. Swap stayed flat at 543 MB, so it wasn't growing. Home Assistant Core was steady at about 1 GB.
- Reliability: 29 tracks analysed, 0 analysis failures, no worker-unavailable warnings all day.
- Worker speed on real tracks: about 0.18–0.25 s of analysis per second of audio, so 39–43 s for 2.7–3.5-minute tracks (cold starts excluded).
- Hit rate, with debug logging on from 11:50 to 12:17 on Downstairs, real listening, old look-ahead timing: 8 of 8 fades smart, none fell back to standard.
  - Styles: 6 segues, 2 quick cuts, 1 tempo blend.
  - Tempo gaps ranged from 1% to 52%.
  - The incoming analysis finished 15–93 s before each fade (median about 42 s).
  - No worker outages, and every analysis ran on a warm container, taking about 40–48 s.
  - The 2.11.3-sfr1 timing fix should add about 60–70 s to every margin.
- After moving the worker to standard-1 with a 30 s sleepAfter (2026-12-29, 15:28–15:41): 4 of 4 fades smart.
  - Round trips took 64–67 s including a cold start, against about 40 s on a warm standard-2.
  - The analysis still finished 91–121 s before each fade, thanks to the stream-timed look-ahead.
- First two fades looked at in detail:
  - Featherstone → Bloom: a 2-bar quick cut, 112 → 96 BPM.
  - Bloom → Daylight: a tempo blend, 96 → 97 BPM.
- Timing risk:
  - In flow mode, the next item's stream details sometimes arrive only about 1 minute before the fade. Look-ahead waited for them, so Bloom's analysis finished only 15 s before its fade, against 71 s for Daylight.
  - Real cause, found from the debug logs: the flow stream runs about 74 s ahead of what is heard on Downstairs, because Sonos and Sendspin buffer that much. Music Assistant's `current_item` and `elapsed_time` follow what is heard, while the fade is planned when the stream reaches the end of the track.
  - Results: Daughters' analysis finished 17 s before its fade; all 3 of 3 logged fades were still smart.
  - Fix (2.11.3-sfr1): look-ahead now follows the streamed item (`index_in_buffer`). It prepares the item after that one 15 s after the stream starts it, once the streamed item's own buffer is ready. That guard is needed because `prepare_next_audio_buffer` replaces a preparation running for another item.
  - Before the stream details load, "already analysed" is checked from the track's provider mappings.
  - `tests/test_lookahead.py` covers it.

## Decisions
- Cloud: Cloudflare first, reusing the existing Cloudflare and Pulumi setup in ~/dev/infrastructure. AWS comes later, if at all.
- Repo: ~/dev/smart-fades-remote, pushed to a private GitHub repo at first, and made public only if the proof of concept proves viable and worth sharing.
- Scope of our version: only the Smart Fades plugin folder (plus the worker and deploy files), never a fork of all of Music Assistant.

## 2026-12-29: one codebase, no fork

The fork (`smart_fades/` with `facade.py`/`backends.py`, and `worker/`) is gone. Both the
Pi app and the Cloudflare worker now run the upstream pull request branch's Smart Fades
folder byte for byte, on the official 2.11.3 server image, and the worker image is the
branch's own `Dockerfile.smart-fades-worker` (the model is baked in, because Cloudflare
Containers have no persistent storage). Their versions record the branch commit, and
`scripts/check-drift.sh` fails if either is behind the branch. The settings keys changed with
it (`analyze_on`, `worker_url`, `worker_token`), so they were set again after the switch.
