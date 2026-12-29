"""
Smart Fades analysis worker, for a Smart Fades provider set up to analyze remotely.

Run it from the image Dockerfile.smart-fades-worker builds: the Music Assistant image of
the same version as the server, so it analyzes with the same code and models, with the
Beat This! checkpoint baked in. Set SMART_FADES_WORKER_TOKEN to a long random token.

It analyzes one track at a time, received as FLAC, with SmartFadesProvider, and returns
the analysis as JSON. See "Remote analysis" in README.md for its API, and remote.py for
the client.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final

from aiohttp import web
from music_assistant_models.enums import ContentType, MediaType
from music_assistant_models.media_items import AudioFormat
from music_assistant_models.provider import ProviderManifest

from music_assistant.constants import MASS_VERSION
from music_assistant.models.audio_analysis import AudioAnalysisError

from .constants import (
    ANALYSIS_VERSION,
    HEADER_ANALYSIS_VERSION,
    HEADER_SAMPLE_RATE,
    WORKER_ANALYZE_PATH,
    WORKER_INFO_PATH,
    WORKER_PROTOCOL,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .provider import SmartFadesProvider

LOGGER = logging.getLogger("smart_fades_worker")
LOAD_TASK: Final = web.AppKey("load_task", asyncio.Task[None])
# FLAC of the longest track Smart Fades analyzes (ACCUMULATING_ANALYSIS_MAX_DURATION_SECONDS)
MAX_UPLOAD_BYTES: Final = 256 * 1024 * 1024
# How much audio is fed to the analysis at a time, as Music Assistant's stream does.
CHUNK_SECONDS: Final = 1


def main() -> None:
    """Run the worker, configured from the environment."""
    logging.basicConfig(
        level=os.environ.get("SMART_FADES_WORKER_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    token = os.environ.get("SMART_FADES_WORKER_TOKEN")
    if not token:
        msg = "Set SMART_FADES_WORKER_TOKEN to the token the Smart Fades provider will send"
        raise SystemExit(msg)
    web.run_app(create_app(Analyzer(), token), port=int(os.environ.get("PORT", "8080")))


def create_app(analyzer: Analyzer, token: str) -> web.Application:
    """
    Return the worker's web app.

    :param analyzer: Loads the models and analyzes the tracks.
    :param token: The bearer token every request must carry.
    """

    @web.middleware
    async def check_token(
        request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
    ) -> web.StreamResponse:
        supplied = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise _error(web.HTTPUnauthorized, "invalid token")
        return await handler(request)

    async def info(_request: web.Request) -> web.Response:
        return web.json_response(
            {
                "protocol": WORKER_PROTOCOL,
                "analysis_version": ANALYSIS_VERSION,
                "music_assistant_version": MASS_VERSION,
            }
        )

    async def analyze(request: web.Request) -> web.Response:
        if request.headers.get(HEADER_ANALYSIS_VERSION) != str(ANALYSIS_VERSION):
            raise _error(
                web.HTTPConflict, f"this worker produces analysis version {ANALYSIS_VERSION}"
            )
        try:
            sample_rate = int(request.headers[HEADER_SAMPLE_RATE])
        except (KeyError, ValueError) as err:
            raise _error(web.HTTPBadRequest, f"{HEADER_SAMPLE_RATE} is missing") from err
        if not (flac := await request.read()):
            raise _error(web.HTTPBadRequest, "no audio was sent")
        started = time.monotonic()
        try:
            analysis = await analyzer.analyze(flac, sample_rate)
        except AudioAnalysisError as err:
            # the client records this as the track's analysis failure, as local analysis does
            raise _error(web.HTTPUnprocessableEntity, err.reason) from err
        LOGGER.info(
            "Analyzed %.1f MB of FLAC in %.1fs", len(flac) / 1e6, time.monotonic() - started
        )
        return web.json_response({"analysis": analysis})

    app = web.Application(middlewares=[check_token], client_max_size=MAX_UPLOAD_BYTES)
    app.router.add_get(WORKER_INFO_PATH, info)
    app.router.add_post(WORKER_ANALYZE_PATH, analyze)

    async def load_models(app: web.Application) -> None:
        # in the background, so the worker answers (503 to analyses) while they load
        app[LOAD_TASK] = asyncio.create_task(analyzer.load())

    app.on_startup.append(load_models)
    return app


class Analyzer:
    """Runs SmartFadesProvider's analysis on one track at a time, outside Music Assistant."""

    def __init__(self) -> None:
        """Initialize the analyzer; ``load`` loads the models."""
        self._provider: SmartFadesProvider | None = None
        self._load_error: str | None = None
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        """Load the models, as the provider does when Music Assistant loads it."""
        from .provider import SmartFadesProvider  # noqa: PLC0415 - imports torch

        manifest = ProviderManifest.from_dict(
            json.loads((Path(__file__).parent / "manifest.json").read_text(encoding="utf-8"))
        )
        provider = SmartFadesProvider(_worker_mass(), manifest, _worker_config(), set())
        started = time.monotonic()
        try:
            await provider.handle_async_init()
        except Exception as err:
            LOGGER.exception("Could not load the Smart Fades models")
            self._load_error = str(err)
            return
        LOGGER.info("Loaded the Smart Fades models in %.1fs", time.monotonic() - started)
        self._provider = provider

    async def analyze(self, flac: bytes, sample_rate: int) -> dict[str, Any]:
        """
        Analyze one track and return the analysis.

        :param flac: The track as mono FLAC.
        :param sample_rate: The sample rate to analyze it at: the one it was streamed at.
        :raises AudioAnalysisError: When the analysis failed for this track.
        """
        if (provider := self._provider) is None:
            reason = f"the models failed to load: {self._load_error}" if self._load_error else None
            raise _error(web.HTTPServiceUnavailable, reason or "the models are still loading")
        async with self._lock:
            pcm = await _decode(flac, sample_rate)
            audio_format = AudioFormat(
                content_type=ContentType.PCM_F32LE,
                sample_rate=sample_rate,
                bit_depth=32,
                channels=1,
            )
            session_id = uuid.uuid4().hex
            streamdetails = SimpleNamespace(
                item_id=session_id,
                provider="smart_fades_worker",
                uri="",
                media_type=MediaType.TRACK,
            )
            # the hooks Music Assistant's analysis controller calls via start_analysis/finalize,
            # without the stored-analysis bookkeeping that needs a Music Assistant database
            if not await provider._start_analysis(session_id, streamdetails, audio_format):  # type: ignore[arg-type]
                raise AudioAnalysisError("the analysis declined this track")
            chunk_bytes = sample_rate * 4 * CHUNK_SECONDS
            try:
                for offset in range(0, len(pcm), chunk_bytes):
                    await provider.process_pcm_chunk(session_id, pcm[offset : offset + chunk_bytes])
                analysis = await provider._finalize(session_id)
            except BaseException:
                await provider.cancel(session_id)
                raise
            if analysis is None:
                raise AudioAnalysisError("no analysis could be made of this audio")
            return analysis.to_dict()


def _worker_mass() -> Any:
    """Return what SmartFadesProvider uses of Music Assistant, for running it on its own."""

    def ensure_inference_runtime_configured() -> None:
        import torch  # noqa: PLC0415

        # nothing else runs here, so the analysis may use every core
        torch.set_num_threads(os.cpu_count() or 1)

    audio_analysis = SimpleNamespace(
        # no semaphore: offloaded work runs in a thread with no limit beyond the lock above
        analysis_semaphore=None,
        ensure_inference_runtime_configured=ensure_inference_runtime_configured,
        # nothing plays here, so beat inference is never paced for playback
        playback_active=lambda: False,
    )
    return SimpleNamespace(cache=None, streams=SimpleNamespace(audio_analysis=audio_analysis))


def _worker_config() -> Any:
    """Return a provider config holding only defaults."""
    return SimpleNamespace(
        instance_id="smart_fades",
        name=None,
        values={},
        setup_data={},
        get_value=lambda _key, default=None: default,
    )


async def _decode(flac: bytes, sample_rate: int) -> bytes:
    """Decode FLAC to mono 32-bit float PCM at the given sample rate."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
        "-f", "f32le", "-ac", "1", "-ar", str(sample_rate), "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )  # fmt: skip
    pcm, err = await proc.communicate(flac)
    if proc.returncode != 0 or not pcm:
        raise _error(web.HTTPBadRequest, f"can't decode the audio: {err.decode()[-300:]}")
    return pcm


def _error(status: type[web.HTTPException], message: str) -> web.HTTPException:
    return status(text=json.dumps({"error": message}), content_type="application/json")


if __name__ == "__main__":
    main()
