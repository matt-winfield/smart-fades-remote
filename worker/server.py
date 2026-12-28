"""
Smart Fades analysis worker.

Runs inside the official Music Assistant image, so it analyzes with exactly the code a
Music Assistant install of the same version would run locally. Takes one track as FLAC
over HTTP and returns the Smart Fades analysis as JSON.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.metadata
import json
import logging
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from aiohttp import web
from music_assistant_models.enums import ContentType
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.provider import ProviderManifest

from music_assistant.providers import smart_fades
from music_assistant.providers.smart_fades.protocol import (
    ANALYZE_PATH,
    HEADER_ANALYSIS_VERSION,
    HEADER_ITEM,
    HEADER_PROTOCOL,
    HEADER_SAMPLE_RATE,
    INFO_PATH,
    PROTOCOL_VERSION,
    protocol_compatible,
    upstream_analysis_version,
)

LOGGER = logging.getLogger("smart_fades_worker")
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
CHUNK_SECONDS = 1


class _StubAnalysisController:
    """The parts of Music Assistant's analysis controller the provider touches."""

    analysis_semaphore = None  # offloads fall back to asyncio.to_thread

    def ensure_inference_runtime_configured(self) -> None:
        import torch  # noqa: PLC0415

        torch.set_num_threads(max(1, os.cpu_count() or 1))

    def playback_active(self) -> bool:
        return False  # nothing plays here, so beat inference is never paced


class Engine:
    """Loads the upstream Smart Fades models once and analyzes one track at a time."""

    def __init__(self) -> None:
        self.provider: Any = None
        self.ready = asyncio.Event()
        self.error: str | None = None
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        try:
            from music_assistant.providers.smart_fades.provider import (  # noqa: PLC0415
                SmartFadesProvider,
            )

            package_dir = Path(smart_fades.__file__).parent
            manifest = ProviderManifest.from_dict(
                json.loads((package_dir / "manifest.json").read_text(encoding="utf-8"))
            )
            config = SimpleNamespace(
                instance_id="smart_fades",
                name=None,
                values={},
                get_value=lambda _key, default=None: default,
            )
            mass = SimpleNamespace(
                cache=None,
                streams=SimpleNamespace(audio_analysis=_StubAnalysisController()),
            )
            provider = SmartFadesProvider(mass, manifest, config, set())
            if provider.analysis_version != upstream_analysis_version():
                msg = "analysis_version mismatch between provider.py and its AST read"
                raise RuntimeError(msg)
            started = time.monotonic()
            await provider.handle_async_init()
            LOGGER.info("Models loaded in %.1fs", time.monotonic() - started)
            self.provider = provider
        except Exception as err:
            LOGGER.exception("Could not load the Smart Fades models")
            self.error = str(err)
        finally:
            self.ready.set()

    async def analyze(self, flac: bytes, sample_rate: int, item: str) -> tuple[dict[str, Any], dict[str, float]]:
        await self.ready.wait()
        if self.provider is None:
            raise web.HTTPServiceUnavailable(
                text=json.dumps({"error": f"models failed to load: {self.error}"}),
                content_type="application/json",
            )
        async with self._lock:
            timings: dict[str, float] = {}
            started = time.monotonic()
            pcm = await _decode_flac(flac, sample_rate)
            timings["decode_s"] = round(time.monotonic() - started, 2)
            audio_format = AudioFormat(
                content_type=ContentType.PCM_F32LE,
                sample_rate=sample_rate,
                bit_depth=32,
                channels=1,
            )
            session_id = uuid.uuid4().hex
            streamdetails = SimpleNamespace(item_id=item, provider="remote", uri=item)
            analysis_started = time.monotonic()
            provider = self.provider
            if not await provider._start_analysis(session_id, streamdetails, audio_format):  # noqa: SLF001
                raise web.HTTPUnprocessableEntity(
                    text=json.dumps({"error": "the analysis declined this track"}),
                    content_type="application/json",
                )
            chunk = sample_rate * 4 * CHUNK_SECONDS
            try:
                for offset in range(0, len(pcm), chunk):
                    await provider.process_pcm_chunk(session_id, pcm[offset : offset + chunk])
                analysis = await provider._finalize(session_id)  # noqa: SLF001
            except BaseException:
                await provider.cancel(session_id)
                raise
            timings["analysis_s"] = round(time.monotonic() - analysis_started, 2)
            timings["audio_s"] = round(len(pcm) / 4 / sample_rate, 1)
            if analysis is None:
                raise web.HTTPUnprocessableEntity(
                    text=json.dumps({"error": "no analysis could be made of this audio"}),
                    content_type="application/json",
                )
            return analysis.to_dict(), timings


async def _decode_flac(flac: bytes, sample_rate: int) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
        "-f", "f32le", "-ac", "1", "-ar", str(sample_rate), "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    pcm, err = await proc.communicate(flac)
    if proc.returncode != 0 or not pcm:
        raise web.HTTPBadRequest(
            text=json.dumps({"error": f"could not decode the audio: {err.decode()[-300:]}"}),
            content_type="application/json",
        )
    return pcm


def _model_hashes() -> dict[str, str]:
    resources = Path(smart_fades.__file__).parent / "resources"
    return {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        for path in sorted(resources.iterdir())
        if path.suffix in {".pt", ".npz"}
    }


def build_info() -> dict[str, Any]:
    """Describe this worker; the Cloudflare Worker serves this too, generated at build time."""
    return {
        "protocol": PROTOCOL_VERSION,
        "analysis_domain": "smart_fades",
        "analysis_version": upstream_analysis_version(),
        "ma_version": importlib.metadata.version("music-assistant"),
        "torch_version": importlib.metadata.version("torch"),
        "models": _model_hashes(),
    }


def _json_error(status: type[web.HTTPException], message: str) -> web.HTTPException:
    return status(text=json.dumps({"error": message}), content_type="application/json")


def create_app(engine: Engine, token: str | None) -> web.Application:
    info = build_info()

    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if request.path == "/healthz" or not token:
            return await handler(request)
        supplied = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise _json_error(web.HTTPUnauthorized, "invalid token")
        return await handler(request)

    async def get_info(_request: web.Request) -> web.Response:
        return web.json_response({**info, "ready": engine.provider is not None, "error": engine.error})

    async def healthz(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "ready": engine.provider is not None})

    async def post_analyze(request: web.Request) -> web.Response:
        protocol = request.headers.get(HEADER_PROTOCOL, "")
        if not protocol_compatible(protocol):
            raise _json_error(web.HTTPConflict, f"protocol {protocol!r} is not compatible with {PROTOCOL_VERSION}")
        expected = request.headers.get(HEADER_ANALYSIS_VERSION, "")
        if expected != str(info["analysis_version"]):
            raise _json_error(
                web.HTTPConflict,
                f"this worker produces analysis version {info['analysis_version']}, not {expected!r}",
            )
        try:
            sample_rate = int(request.headers.get(HEADER_SAMPLE_RATE, ""))
        except ValueError as err:
            raise _json_error(web.HTTPBadRequest, f"missing {HEADER_SAMPLE_RATE}") from err
        flac = await request.read()
        if not flac:
            raise _json_error(web.HTTPBadRequest, "empty body")
        item = request.headers.get(HEADER_ITEM, "unknown")
        started = time.monotonic()
        try:
            analysis, timings = await engine.analyze(flac, sample_rate, item)
        except Exception as err:
            # answered as JSON, so the Cloudflare Worker can tell it from a platform error
            LOGGER.exception("Analysis of %s failed", item)
            raise _json_error(web.HTTPInternalServerError, f"analysis failed: {err}") from err
        timings["total_s"] = round(time.monotonic() - started, 2)
        LOGGER.info("Analyzed %s (%.1f MB): %s", item, len(flac) / 1e6, timings)
        return web.json_response(
            {
                "protocol": PROTOCOL_VERSION,
                "analysis_version": info["analysis_version"],
                "analysis": analysis,
                "timings": timings,
            }
        )

    app = web.Application(middlewares=[auth], client_max_size=MAX_UPLOAD_BYTES)
    app.router.add_get("/healthz", healthz)
    app.router.add_get(INFO_PATH, get_info)
    app.router.add_post(ANALYZE_PATH, post_analyze)

    async def start_engine(_app: web.Application) -> None:
        asyncio.get_running_loop().create_task(engine.load())

    app.on_startup.append(start_engine)
    return app


def main() -> None:
    logging.basicConfig(level=os.environ.get("SFR_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if os.environ.get("SFR_PRINT_INFO"):
        print(json.dumps(build_info()))  # noqa: T201
        return
    token = os.environ.get("SFR_TOKEN") or None
    if token is None and os.environ.get("SFR_ALLOW_NO_TOKEN") != "1":
        msg = "Set SFR_TOKEN (or SFR_ALLOW_NO_TOKEN=1 behind an authenticating proxy)"
        raise SystemExit(msg)
    web.run_app(create_app(Engine(), token), port=int(os.environ.get("PORT", "8080")))


if __name__ == "__main__":
    main()
