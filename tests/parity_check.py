"""
Parity check: analyze one track locally (upstream provider, as Music Assistant feeds it)
and remotely (through the plugin's RemoteSession + RemoteBackend), then compare.

Run inside the Music Assistant image with this repo's smart_fades folder installed, e.g.:
  docker run --rm --network host -v "$PWD:/repo" --entrypoint /app/venv/bin/python \
    smart-fades-worker:dev /repo/tests/parity_check.py http://localhost:18080 devtoken [audio-file]
Without an audio file it synthesizes a 60 s, 124 BPM test track.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import numpy as np
from music_assistant_models.enums import ContentType
from music_assistant_models.media_items import AudioFormat

sys.path.insert(0, "/worker")
from server import Engine  # noqa: E402

from music_assistant.providers.smart_fades.protocol import upstream_analysis_version  # noqa: E402
from music_assistant.providers.smart_fades.remote import RemoteBackend, RemoteSession  # noqa: E402

SAMPLE_RATE = 44100
FORMAT = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=SAMPLE_RATE, bit_depth=16, channels=2)


def load_pcm(path: str | None) -> bytes:
    """Decode a file (or synthesize a track) to stereo s16le, the way a playback buffer holds it."""
    if path:
        source = ["-i", path]
    else:
        # kick on every beat at 124 BPM, a bass line and a chord pad
        beat = 60 / 124
        expr = (
            f"0.8*exp(-30*mod(t,{beat}))*sin(2*PI*55*t)"
            f"+0.25*sin(2*PI*(110+55*floor(mod(t/{beat * 4},2)))*t)"
            "+0.12*sin(2*PI*220*t)+0.1*sin(2*PI*277.18*t)+0.1*sin(2*PI*329.63*t)"
        )
        expr = expr.replace(",", "\\,")  # commas separate filters unless escaped
        source = ["-f", "lavfi", "-i", f"aevalsrc={expr}|{expr}:s={SAMPLE_RATE}:d=60"]
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", *source, "-f", "s16le", "-ac", "2",
         "-ar", str(SAMPLE_RATE), "pipe:1"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip


async def analyze_local(pcm: bytes) -> dict:
    engine = Engine()
    await engine.load()
    provider = engine.provider
    streamdetails = SimpleNamespace(item_id="parity", provider="local", uri="parity://local")
    await provider._start_analysis("local", streamdetails, FORMAT)  # noqa: SLF001
    chunk = SAMPLE_RATE * 4  # one second of stereo s16le
    for offset in range(0, len(pcm), chunk):
        await provider.process_pcm_chunk("local", pcm[offset : offset + chunk])
    return (await provider._finalize("local")).to_dict()  # noqa: SLF001


async def analyze_remote(pcm: bytes, url: str, token: str) -> tuple[dict, dict, int, float]:
    backend = RemoteBackend(url, token, upstream_analysis_version())
    availability = await backend.is_available()
    print("availability:", availability)
    if not availability.ok:
        raise SystemExit(1)
    session = RemoteSession(FORMAT, "parity://remote")
    await session.start()
    chunk = SAMPLE_RATE * 4
    for offset in range(0, len(pcm), chunk):
        await session.feed(pcm[offset : offset + chunk])
    flac = await session.finish()
    started = time.monotonic()
    analysis, timings = await backend.analyze(flac, FORMAT, "parity://remote")
    elapsed = time.monotonic() - started
    await backend.close()
    return analysis, timings, len(flac), elapsed


def compare(local: dict, remote: dict) -> bool:
    lb, rb = np.array(local["beats"]), np.array(remote["beats"])
    n = min(len(lb), len(rb))
    report = {
        "bpm": (local["bpm"], remote["bpm"]),
        "beats": (len(lb), len(rb)),
        "downbeats": (len(local["downbeats"]), len(remote["downbeats"])),
        "key": (f"{local.get('key')} {local.get('mode')}", f"{remote.get('key')} {remote.get('mode')}"),
        "beat_time_max_diff_s": float(np.max(np.abs(lb[:n] - rb[:n]))) if n else None,
        "rms_energy_max_diff": float(np.max(np.abs(np.array(local["rms_energy"]) - np.array(remote["rms_energy"])))),
        "duration": (local["duration"], remote["duration"]),
    }
    print(json.dumps(report, indent=2))
    return (
        abs(local["bpm"] - remote["bpm"]) < 0.5
        and len(lb) == len(rb)
        and (report["beat_time_max_diff_s"] or 0) < 0.03
        and report["key"][0] == report["key"][1]
    )


async def main() -> None:
    url, token = sys.argv[1], sys.argv[2]
    pcm = load_pcm(sys.argv[3] if len(sys.argv) > 3 else None)
    print(f"audio: {len(pcm) / SAMPLE_RATE / 4:.1f}s")
    local = await analyze_local(pcm)
    remote, timings, flac_bytes, elapsed = await analyze_remote(pcm, url, token)
    print(f"remote: {flac_bytes / 1e6:.2f} MB FLAC, {elapsed:.1f}s round trip, worker timings {timings}")
    ok = compare(local, remote)
    print("PARITY", "OK" if ok else "MISMATCH")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    asyncio.run(main())
