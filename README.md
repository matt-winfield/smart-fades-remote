# Smart Fades remote

A proof of concept: Music Assistant's Smart Fades plugin, changed so its audio analysis
(beats, tempo, key, vocals) can run on another machine, here Cloudflare Containers,
instead of on the Music Assistant host. Useful when Music Assistant runs on hardware too
small for the ML models, such as a Raspberry Pi.

See [PLAN.md](PLAN.md) for the design, compatibility rules and later phases.

## Layout

- `smart_fades/`: the plugin, upstream 2.11.1 (`UPSTREAM_VERSION`, `UPSTREAM_COMMIT`) plus
  `facade.py`, `backends.py`, `remote.py` and `protocol.py`. Defaults to analysing locally,
  exactly as upstream; a "Where to analyze" setting switches to a remote worker. When the
  worker is unavailable, tracks get a normal crossfade and the reason is logged.
  `lookahead.py` (remote mode) has the next queued track buffered and analysed while the
  current one plays, so the first fade into it can be smart; playback reuses that buffer.
- `upstream/smart_fades/`: the pristine upstream copy, for diffing on upgrades.
- `worker/`: the analysis worker, an HTTP server that runs the upstream analyser inside
  the Music Assistant image (`docker build -f worker/Dockerfile .`).
- `cloudflare/`: a Worker that checks the token, answers `/v1/info` itself and forwards
  `/v1/analyze` to the worker image on Cloudflare Containers.
- `ha-app/`: a local Home Assistant app: the official Music Assistant app with this
  plugin; imports the official app's data once from a backup.
- `scripts/`: `worker-info.sh` (build the amd64 image, write the info the Worker serves),
  `deploy-ha-app.sh user@host`, `upstream_check.py` (what a Music Assistant release changes
  for this repo: `--repo <server clone> --base 2.11.1 --to 2.11.3`).
- `tests/parity_check.py`: analyses one track locally and remotely and compares.

## Deploy

```sh
./scripts/worker-info.sh
cd cloudflare && pnpm install && pnpm typecheck && pnpm lint && npx wrangler deploy
npx wrangler secret put SFR_TOKEN
```
