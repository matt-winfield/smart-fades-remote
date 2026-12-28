"""Remote analysis backend: sends each track to a Smart Fades worker over HTTP."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from typing import TYPE_CHECKING, Any, Final

import aiohttp

from .backends import AnalysisBackend, Availability
from .protocol import (
    ANALYZE_PATH,
    AUDIO_CONTENT_TYPE,
    HEADER_ANALYSIS_VERSION,
    HEADER_ITEM,
    HEADER_PROTOCOL,
    HEADER_SAMPLE_RATE,
    INFO_PATH,
    PROTOCOL_VERSION,
    protocol_compatible,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from music_assistant_models.media_items import AudioFormat

# A healthy worker is trusted for this long before it is checked again.
OK_CACHE_SECONDS: Final = 1800.0
# An unavailable worker is checked again after this long.
RETRY_SECONDS: Final = 60.0
INFO_TIMEOUT: Final = aiohttp.ClientTimeout(total=20)
# Covers a cold container start plus the analysis itself.
ANALYZE_TIMEOUT: Final = aiohttp.ClientTimeout(total=600, sock_connect=20)
# attempts at one upload, and the wait between them
ANALYZE_ATTEMPTS: Final = 2
ANALYZE_RETRY_DELAY: Final = 5.0
# upload in pieces this big, so sending a track never holds the event loop
UPLOAD_CHUNK_BYTES: Final = 64 * 1024

# Raw PCM container formats ffmpeg reads from stdin, by Music Assistant content type value.
_RAW_PCM_FORMATS: Final = frozenset({"s16le", "s24le", "s32le", "f32le", "f64le"})


class RemoteError(Exception):
    """A remote analysis could not be done; ``reason`` says why."""

    def __init__(self, reason: str, *, incompatible: bool = False) -> None:
        """
        Initialize the error.

        :param reason: Why the worker could not analyze the track.
        :param incompatible: Whether the worker is reachable but speaks an incompatible version.
        """
        super().__init__(reason)
        self.reason = reason
        self.incompatible = incompatible


class RemoteBackend(AnalysisBackend):
    """A Smart Fades worker reached over HTTP (a mini PC, Cloudflare or AWS)."""

    name = "remote"

    def __init__(self, url: str, token: str, expected_analysis_version: int) -> None:
        """
        Initialize the backend.

        :param url: Base URL of the worker, e.g. https://smart-fades.example.workers.dev.
        :param token: Bearer token the worker accepts.
        :param expected_analysis_version: The analysis_version the installed Smart Fades expects.
        """
        self._url = url.rstrip("/")
        self._token = token
        self._expected_analysis_version = expected_analysis_version
        self._session: aiohttp.ClientSession | None = None
        self._last: Availability | None = None
        self._checked_at = 0.0
        self._check_lock = asyncio.Lock()
        self.worker_info: dict[str, Any] = {}

    @property
    def last_availability(self) -> Availability | None:
        """Return the last availability this backend reported."""
        return self._last

    def describe(self) -> str:
        """Return a short description of this backend."""
        return f"remote worker {self._url}"

    def mark_unavailable(self, reason: str) -> Availability:
        """
        Record that the worker failed, so it is checked again before the next track.

        :param reason: Why the worker is unavailable.
        """
        self._last = Availability(False, reason)
        self._checked_at = time.monotonic()
        return self._last

    async def is_available(self, *, force: bool = False) -> Availability:
        """Check the worker is reachable, authorised, healthy and compatible (cached)."""
        async with self._check_lock:
            if not force and self._last is not None:
                age = time.monotonic() - self._checked_at
                if age < (OK_CACHE_SECONDS if self._last.ok else RETRY_SECONDS):
                    return self._last
            self._last = await self._check()
            self._checked_at = time.monotonic()
            return self._last

    async def analyze(
        self, flac: bytes, audio_format: AudioFormat, item_uri: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """
        Send one track to the worker and return its analysis and timings.

        :param flac: The track as mono FLAC.
        :param audio_format: Format of the track as it was decoded for playback.
        :param item_uri: The track's URI, for the worker's logs.
        :raises RemoteError: When the worker cannot analyze the track.
        """
        headers = {
            **self._headers(),
            "Content-Type": AUDIO_CONTENT_TYPE,
            HEADER_ANALYSIS_VERSION: str(self._expected_analysis_version),
            HEADER_SAMPLE_RATE: str(audio_format.sample_rate),
            HEADER_ITEM: item_uri.encode("ascii", "replace").decode()[:200],
        }
        body = await self._post_analyze(flac, headers)
        if not protocol_compatible(str(body.get("protocol", ""))):
            raise RemoteError(
                f"worker speaks protocol {body.get('protocol')}, this plugin {PROTOCOL_VERSION}",
                incompatible=True,
            )
        if body.get("analysis_version") != self._expected_analysis_version:
            raise RemoteError(
                f"worker produced analysis version {body.get('analysis_version')}, "
                f"Smart Fades expects {self._expected_analysis_version}",
                incompatible=True,
            )
        analysis = body.get("analysis")
        if not isinstance(analysis, dict):
            raise RemoteError("worker returned no analysis", incompatible=True)
        timings = body.get("timings")
        return analysis, timings if isinstance(timings, dict) else {}

    async def _post_analyze(self, flac: bytes, headers: dict[str, str]) -> dict[str, Any]:
        # a cloud worker can fail transiently (a container starting or being replaced),
        # so a server error or dropped connection is retried before giving up
        for attempt in range(1, ANALYZE_ATTEMPTS + 1):
            try:
                async with self._http().post(
                    f"{self._url}{ANALYZE_PATH}",
                    data=_chunks(flac),
                    headers={**headers, "Content-Length": str(len(flac))},
                    timeout=ANALYZE_TIMEOUT,
                ) as resp:
                    if resp.status >= 500 and attempt < ANALYZE_ATTEMPTS:
                        await asyncio.sleep(ANALYZE_RETRY_DELAY)
                        continue
                    return await self._json_or_reason(resp)
            except TimeoutError as err:
                raise RemoteError("timed out waiting for the worker") from err
            except aiohttp.ClientError as err:
                if attempt < ANALYZE_ATTEMPTS:
                    await asyncio.sleep(ANALYZE_RETRY_DELAY)
                    continue
                raise RemoteError(f"could not reach the worker: {err}") from err
        raise AssertionError("unreachable")

    async def close(self) -> None:
        """Close the HTTP session."""
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _check(self) -> Availability:
        if not self._url.startswith(("http://", "https://")):
            return Availability(False, "no valid worker URL is configured")
        if not self._token:
            return Availability(False, "no worker token is configured")
        try:
            async with self._http().get(
                f"{self._url}{INFO_PATH}", headers=self._headers(), timeout=INFO_TIMEOUT
            ) as resp:
                info = await self._json_or_reason(resp)
        except RemoteError as err:
            return Availability(False, err.reason)
        except TimeoutError:
            return Availability(False, "timed out checking the worker")
        except aiohttp.ClientError as err:
            return Availability(False, f"could not reach the worker: {err}")
        self.worker_info = info
        protocol = str(info.get("protocol", ""))
        if not protocol_compatible(protocol):
            return Availability(
                False, f"incompatible worker: protocol {protocol}, this plugin {PROTOCOL_VERSION}"
            )
        version = info.get("analysis_version")
        if version != self._expected_analysis_version:
            return Availability(
                False,
                f"incompatible worker: it produces analysis version {version}, "
                f"Smart Fades here expects {self._expected_analysis_version}",
            )
        built_from = info.get("ma_version", "unknown")
        return Availability(
            True,
            f"remote worker ready (protocol {protocol}, analysis version {version}, "
            f"built from Music Assistant {built_from})",
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}", HEADER_PROTOCOL: PROTOCOL_VERSION}

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    @staticmethod
    async def _json_or_reason(resp: aiohttp.ClientResponse) -> dict[str, Any]:
        if resp.status in (401, 403):
            raise RemoteError("the worker rejected the token")
        text = await resp.text(errors="replace")
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if resp.status >= 400 or not isinstance(body, dict):
            detail = body.get("error") if isinstance(body, dict) else " ".join(text.split())[:200]
            raise RemoteError(f"worker answered HTTP {resp.status}" + (f": {detail}" if detail else ""))
        return body


class RemoteSession:
    """Encodes one track's PCM to mono FLAC in an ffmpeg process while it streams in."""

    def __init__(self, audio_format: AudioFormat, item_uri: str) -> None:
        """
        Initialize the session; call ``start`` before feeding audio.

        :param audio_format: Format of the PCM chunks that will be fed.
        :param item_uri: The track's URI.
        """
        self.audio_format = audio_format
        self.item_uri = item_uri
        self.started_at = time.monotonic()
        self.pcm_bytes = 0
        self._proc: asyncio.subprocess.Process | None = None
        self._reader: asyncio.Task[bytes] | None = None

    async def start(self) -> None:
        """Start the encoder; raises ValueError for a PCM format it cannot read."""
        raw = str(self.audio_format.content_type.value)
        if raw not in _RAW_PCM_FORMATS:
            msg = f"unsupported PCM format {raw}"
            raise ValueError(msg)
        self._proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            raw,
            "-ar",
            str(self.audio_format.sample_rate),
            "-ac",
            str(self.audio_format.channels),
            "-i",
            "pipe:0",
            "-ac",
            "1",
            "-c:a",
            "flac",
            "-sample_fmt",
            "s32",
            "-bits_per_raw_sample",
            "24",
            "-compression_level",
            "5",
            "-f",
            "flac",
            "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout = self._proc.stdout
        assert stdout is not None
        self._reader = asyncio.create_task(stdout.read())

    async def feed(self, pcm_chunk: bytes) -> None:
        """
        Encode a chunk of PCM, waiting while the encoder is busy.

        :param pcm_chunk: Raw PCM in the session's format.
        """
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            return
        proc.stdin.write(pcm_chunk)
        await proc.stdin.drain()
        self.pcm_bytes += len(pcm_chunk)

    async def finish(self) -> bytes:
        """Close the input and return the encoded FLAC (empty if nothing was fed)."""
        proc, reader = self._proc, self._reader
        if proc is None or reader is None:
            return b""
        if proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                await proc.stdin.wait_closed()
        flac = await reader
        await proc.wait()
        self._proc = self._reader = None
        return flac if proc.returncode == 0 and self.pcm_bytes else b""

    async def abort(self) -> None:
        """Stop the encoder and drop what it encoded."""
        proc, reader = self._proc, self._reader
        self._proc = self._reader = None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
        if reader is not None:
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await reader


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    view = memoryview(data)
    for offset in range(0, len(view), UPLOAD_CHUNK_BYTES):
        yield bytes(view[offset : offset + UPLOAD_CHUNK_BYTES])
        await asyncio.sleep(0)
