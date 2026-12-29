"""
Smart Fades analysis on a remote worker.

Set up instead of SmartFadesProvider when the settings choose a remote worker, so it
imports no ML stack. While a track streams, its PCM is encoded to mono FLAC in an ffmpeg
process; when the track ends, the FLAC is sent to the worker (see worker.py), which runs
SmartFadesProvider on it and returns the analysis, stored like a local one.

When the worker can't be used (unreachable, wrong token, a different analysis version),
the track is not analyzed and gets a standard crossfade. That is not recorded as an
analysis failure, so the track is analyzed on a later play. A failure the analysis itself
reports (such as no beat found) is recorded, as it is for local analysis.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Any, Final

import aiohttp
from music_assistant_models.enums import MediaType

from music_assistant.models.audio_analysis import AudioAnalysisData, AudioAnalysisError
from music_assistant.models.audio_analysis_provider import (
    ACCUMULATING_ANALYSIS_MAX_DURATION_SECONDS,
    AudioAnalysisProvider,
)

from .config import smart_fades_config_entries
from .constants import (
    ANALYSIS_VERSION,
    CONF_LOOK_AHEAD,
    CONF_WORKER_TOKEN,
    CONF_WORKER_URL,
    HEADER_ANALYSIS_VERSION,
    HEADER_SAMPLE_RATE,
    WORKER_ANALYZE_PATH,
    WORKER_INFO_PATH,
)
from .lookahead import LookAhead

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from music_assistant_models.config_entries import ConfigEntry, ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.media_items import AudioFormat
    from music_assistant_models.provider import ProviderManifest
    from music_assistant_models.streamdetails import StreamDetails

    from music_assistant.mass import MusicAssistant

# A worker that answered is trusted for this long before it is checked again.
WORKER_OK_SECONDS: Final = 1800.0
# A worker that can't be used is checked again after this long.
WORKER_RETRY_SECONDS: Final = 60.0
# Tracks sent to the worker at the same time.
MAX_CONCURRENT_UPLOADS: Final = 2
INFO_TIMEOUT: Final = aiohttp.ClientTimeout(total=20)
# Covers a worker starting up (e.g. a container that scaled to zero) plus the analysis.
ANALYZE_TIMEOUT: Final = aiohttp.ClientTimeout(total=600, sock_connect=20)
# A server error or dropped connection is retried once, after this long.
ANALYZE_RETRY_DELAY: Final = 5.0
# The FLAC is sent in pieces this big, so the upload never holds the event loop.
UPLOAD_CHUNK_BYTES: Final = 64 * 1024
# Music Assistant's raw PCM content types, which are also ffmpeg's input format names.
PCM_FORMATS: Final = frozenset({"s16le", "s24le", "s32le", "f32le", "f64le"})


class RemoteSmartFadesProvider(AudioAnalysisProvider):
    """Smart Fades with the analysis done by a remote worker."""

    analysis_version = ANALYSIS_VERSION
    max_analysis_duration = ACCUMULATING_ANALYSIS_MAX_DURATION_SECONDS
    media_types = frozenset({MediaType.TRACK})

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature],
    ) -> None:
        """Initialize the provider."""
        super().__init__(mass, manifest, config, supported_features)
        # read in handle_async_init, once the stored (encrypted) token can be decrypted
        self._url = ""
        self._token = ""
        self._encoders: dict[str, _FlacEncoder] = {}
        self._uploads = asyncio.Semaphore(MAX_CONCURRENT_UPLOADS)
        self._check_lock = asyncio.Lock()
        # why the worker can't be used, or None while it can
        self._worker_error: str | None = None
        # what the worker said about itself when it was last checked
        self._worker_info: dict[str, Any] = {}
        self._checked_at: float | None = None
        self._look_ahead: LookAhead | None = None

    @property
    def worker_usable(self) -> bool:
        """Return whether the worker could be used when it was last checked or used."""
        return self._checked_at is not None and self._worker_error is None

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the Smart Fades settings, with the worker's status."""
        if self._checked_at is None:
            status = "Checking…"
        elif self._worker_error is None:
            info = self._worker_info
            status = (
                f"Available: remote worker ready (protocol {info.get('protocol')}, analysis "
                f"version {info.get('analysis_version')}, built from Music Assistant "
                f"{info.get('music_assistant_version')})"
            )
        else:
            status = f"Unavailable: {self._worker_error}"
        return smart_fades_config_entries(self, f"remote worker {self._url}", status)

    async def handle_async_init(self) -> None:
        """Check the worker once at load, so a problem with it is logged straight away."""
        self._url = str(self.get_config_value(CONF_WORKER_URL) or "")
        self._token = str(self.get_config_value(CONF_WORKER_TOKEN) or "")
        await self._worker_available()
        if self.get_config_value(CONF_LOOK_AHEAD, True):
            self._look_ahead = LookAhead(self)
            self._look_ahead.start()

    async def unload(self, is_removed: bool = False) -> None:
        """Stop look-ahead, then unload."""
        if self._look_ahead is not None:
            await self._look_ahead.stop()
        await super().unload(is_removed)

    async def process_pcm_chunk(self, session_id: str, pcm_chunk: bytes) -> None:
        """Encode a chunk of the track's audio."""
        if (encoder := self._encoders.get(session_id)) is not None:
            await encoder.feed(pcm_chunk)

    async def cancel(self, session_id: str) -> None:
        """Stop encoding the track."""
        if (encoder := self._encoders.pop(session_id, None)) is not None:
            await encoder.abort()
        await super().cancel(session_id)

    async def _start_analysis(
        self, session_id: str, streamdetails: StreamDetails, audio_format: AudioFormat
    ) -> bool:
        """Start encoding the track, if the worker can be used."""
        if not await self._worker_available():
            self.logger.debug("Not analyzing %s: %s", streamdetails.uri, self._worker_error)
            return False
        encoder = _FlacEncoder(audio_format)
        try:
            await encoder.start()
        except (OSError, ValueError) as err:
            self.logger.warning(
                "Not analyzing %s: can't encode its audio: %s", streamdetails.uri, err
            )
            return False
        self._encoders[session_id] = encoder
        return True

    async def _finalize(self, session_id: str) -> AudioAnalysisData | None:
        """Send the encoded track to the worker and return its analysis."""
        encoder = self._encoders.pop(session_id, None)
        if encoder is None or not (flac := await encoder.finish()):
            return None
        started = time.monotonic()
        try:
            async with self._uploads:
                analysis = await analyze_on_worker(
                    self.mass.http_session,
                    self._url,
                    self._token,
                    flac,
                    encoder.audio_format.sample_rate,
                )
        except WorkerError as err:
            self._set_worker_error(err.reason)
            return None
        self._set_worker_error(None)
        self.logger.debug(
            "Analyzed session %s on the worker in %.1fs (%.1f MB sent)",
            session_id,
            time.monotonic() - started,
            len(flac) / 1e6,
        )
        return analysis

    async def _worker_available(self) -> bool:
        """Return whether the worker can be used, checking it again once the last check is old."""
        async with self._check_lock:
            max_age = WORKER_OK_SECONDS if self._worker_error is None else WORKER_RETRY_SECONDS
            if self._checked_at is None or time.monotonic() - self._checked_at >= max_age:
                try:
                    self._worker_info = await check_worker(
                        self.mass.http_session, self._url, self._token
                    )
                except WorkerError as err:
                    self._set_worker_error(err.reason)
                else:
                    self._set_worker_error(None)
            return self._worker_error is None

    def _set_worker_error(self, reason: str | None) -> None:
        """Record whether the worker can be used, logging when that changes."""
        self._checked_at = time.monotonic()
        if reason == self._worker_error:
            return
        if reason is None:
            self.logger.info("The Smart Fades worker can be used again")
        else:
            self.logger.warning(
                "The Smart Fades worker can't be used, so tracks get a standard crossfade "
                "until it can: %s",
                reason,
            )
        self._worker_error = reason


class WorkerError(Exception):
    """The worker can't be used; ``reason`` says why."""

    def __init__(self, reason: str) -> None:
        """
        Initialize the error.

        :param reason: Why the worker can't be used.
        """
        super().__init__(reason)
        self.reason = reason


async def check_worker(http_session: aiohttp.ClientSession, url: str, token: str) -> dict[str, Any]:
    """
    Check that a worker answers, accepts the token and produces this analysis version.

    :param http_session: The HTTP session to use.
    :param url: Base URL of the worker.
    :param token: The token the worker was started with.
    :return: What the worker says about itself (its /v1/info).
    :raises WorkerError: When the worker can't be used.
    """
    if not url.startswith(("http://", "https://")):
        raise WorkerError("no valid worker URL is set")
    try:
        async with http_session.get(
            f"{url.rstrip('/')}{WORKER_INFO_PATH}",
            headers=_auth_headers(token),
            timeout=INFO_TIMEOUT,
        ) as resp:
            info = await _json_body(resp)
    except TimeoutError as err:
        raise WorkerError("the worker did not answer in time") from err
    except aiohttp.ClientError as err:
        raise WorkerError(f"can't reach the worker: {err}") from err
    if (version := info.get("analysis_version")) != ANALYSIS_VERSION:
        msg = f"the worker produces analysis version {version}, this server {ANALYSIS_VERSION}"
        raise WorkerError(msg)
    return info


async def analyze_on_worker(
    http_session: aiohttp.ClientSession, url: str, token: str, flac: bytes, sample_rate: int
) -> AudioAnalysisData:
    """
    Have the worker analyze one track.

    :param http_session: The HTTP session to use.
    :param url: Base URL of the worker.
    :param token: The token the worker was started with.
    :param flac: The track as mono FLAC.
    :param sample_rate: The sample rate the track was streamed at, to analyze it at.
    :raises WorkerError: When the worker can't be used.
    :raises AudioAnalysisError: When the analysis itself failed for this track.
    """
    headers = {
        **_auth_headers(token),
        "Content-Type": "audio/flac",
        "Content-Length": str(len(flac)),
        HEADER_ANALYSIS_VERSION: str(ANALYSIS_VERSION),
        HEADER_SAMPLE_RATE: str(sample_rate),
    }
    body: dict[str, Any] = {}
    # a server error or dropped connection is often a worker (re)starting, so retry once
    for retry in (True, False):
        try:
            async with http_session.post(
                f"{url.rstrip('/')}{WORKER_ANALYZE_PATH}",
                data=_chunks(flac),
                headers=headers,
                timeout=ANALYZE_TIMEOUT,
            ) as resp:
                if resp.status >= 500 and retry:
                    await asyncio.sleep(ANALYZE_RETRY_DELAY)
                    continue
                if resp.status == 422:
                    # the worker analyzed the track and the analysis failed
                    raise AudioAnalysisError(str((await resp.json()).get("error")))
                body = await _json_body(resp)
                break
        except TimeoutError as err:
            raise WorkerError("the worker did not answer in time") from err
        except aiohttp.ClientError as err:
            if retry:
                await asyncio.sleep(ANALYZE_RETRY_DELAY)
                continue
            raise WorkerError(f"can't reach the worker: {err}") from err
    try:
        return AudioAnalysisData.from_dict(body["analysis"])
    except Exception as err:
        raise WorkerError(f"the worker's analysis can't be read: {err}") from err


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _json_body(resp: aiohttp.ClientResponse) -> dict[str, Any]:
    """Return a worker answer's JSON body, raising WorkerError for an error answer."""
    if resp.status in (401, 403):
        raise WorkerError("the worker rejected the token")
    try:
        body = await resp.json(content_type=None)
    except ValueError:
        body = None
    if resp.status >= 400 or not isinstance(body, dict):
        detail = body.get("error") if isinstance(body, dict) else None
        raise WorkerError(
            f"the worker answered HTTP {resp.status}" + (f": {detail}" if detail else "")
        )
    return body


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    view = memoryview(data)
    for offset in range(0, len(view), UPLOAD_CHUNK_BYTES):
        yield bytes(view[offset : offset + UPLOAD_CHUNK_BYTES])
        await asyncio.sleep(0)


class _FlacEncoder:
    """Encodes one track's PCM to mono FLAC in an ffmpeg process, as it streams in."""

    def __init__(self, audio_format: AudioFormat) -> None:
        """
        Initialize the encoder; call ``start`` before feeding audio.

        :param audio_format: Format of the PCM that will be fed.
        """
        self.audio_format = audio_format
        self._proc: asyncio.subprocess.Process | None = None
        self._output: asyncio.Task[bytes] | None = None
        self._fed = False

    async def start(self) -> None:
        """Start ffmpeg; raises ValueError for a PCM format it can't read."""
        pcm_format = str(self.audio_format.content_type.value)
        if pcm_format not in PCM_FORMATS:
            msg = f"unsupported PCM format {pcm_format}"
            raise ValueError(msg)
        self._proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", pcm_format,
            "-ar", str(self.audio_format.sample_rate),
            "-ac", str(self.audio_format.channels),
            "-i", "pipe:0",
            # mono, as the analysis downmixes anyway; 24 bit keeps it lossless for float input
            "-ac", "1", "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24",
            "-f", "flac", "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        assert self._proc.stdout is not None
        self._output = asyncio.create_task(self._proc.stdout.read())

    async def feed(self, pcm_chunk: bytes) -> None:
        """Encode a chunk of PCM, waiting while ffmpeg is busy."""
        stdin = self._proc.stdin if self._proc is not None else None
        if stdin is None or stdin.is_closing():
            return
        stdin.write(pcm_chunk)
        await stdin.drain()
        self._fed = True

    async def finish(self) -> bytes:
        """Return the encoded FLAC, or nothing when no audio was fed or encoding failed."""
        proc, output = self._proc, self._output
        if proc is None or output is None:
            return b""
        self._proc = self._output = None
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await proc.stdin.wait_closed()
        flac = await output
        await proc.wait()
        return flac if proc.returncode == 0 and self._fed else b""

    async def abort(self) -> None:
        """Stop ffmpeg and drop its output."""
        proc, output = self._proc, self._output
        self._proc = self._output = None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
        if output is not None:
            output.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await output
