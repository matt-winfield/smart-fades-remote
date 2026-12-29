# Smart Fades remote

Deployment of the Smart Fades remote analysis pull request: Music Assistant's Smart Fades
analysis (beats, tempo, key, vocals) running on another machine, here Cloudflare
Containers, instead of on the Music Assistant host (a Raspberry Pi 4).

See [PLAN.md](PLAN.md) for the design, compatibility rules and later phases.

## Layout

This repo holds no Smart Fades code. The code is the upstream pull request branch
`smart-fades-remote-analysis` (in this repo, on top of upstream `dev`), and both the Pi and
the Cloudflare worker run its `music_assistant/providers/smart_fades` folder and
`Dockerfile.smart-fades-worker` exactly as they are on the branch, so what runs here is what
is proposed upstream.

- `SERVER_VERSION`: the official Music Assistant server image both are built on (2.11.3).
  The branch's Smart Fades folder replaces the image's own; its tests pass on 2.11.3.
- `scripts/fetch-code.sh`: puts the branch's folder, worker Dockerfile and compiled Smart
  Fades texts (its `translations/en.json` entries) in `.build/`.
- `server/Dockerfile`: the server image with the branch's Smart Fades folder and texts
  swapped in. Built-in providers take their texts from the compiled `en.json`, not their
  `strings.json`, so without the texts the new settings would have no labels.
- `cloudflare/`: a Worker that checks the token, answers `/v1/info` itself (the image's own
  answer, read at deploy time, plus the branch commit) and forwards `/v1/analyze` to the
  branch's worker image on Cloudflare Containers, built FROM `server/Dockerfile`.
  Containers have no persistent storage, which is why the worker image bakes in the model.
- `ha-app/`: the local Home Assistant app: the official server image with the branch's
  Smart Fades folder; imports the official app's data once from a backup. Its version is
  `<SERVER_VERSION>-pr.<branch commit>`.
- `scripts/check-drift.sh user@host worker-url`: fails unless the Pi app and the worker both
  run the branch's current commit.

## Deploy

After changing the branch, deploy both, so they never drift:

```sh
(cd cloudflare && pnpm install)   # once
./scripts/deploy-worker.sh
./scripts/deploy-ha-app.sh user@host   # then on the Pi: ha apps update local_music_assistant_sf
./scripts/check-drift.sh user@host https://<worker>
```

The Worker needs the secret `SFR_TOKEN` (`npx wrangler secret put SFR_TOKEN`); it is also
passed to the container as `SMART_FADES_WORKER_TOKEN`. In Music Assistant, set Smart Fades'
**Where to analyze** to *Remote worker*, with the Worker's URL and the same token.
