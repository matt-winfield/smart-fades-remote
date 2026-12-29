"""Tests for Smart Fades analysis on a remote worker."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from music_assistant_models.enums import ContentType, MediaType
from music_assistant_models.media_items import AudioFormat

from music_assistant.models.audio_analysis import AudioAnalysisData, AudioAnalysisError
from music_assistant.providers.smart_fades import remote
from music_assistant.providers.smart_fades.constants import ANALYSIS_VERSION, CONF_ANALYSIS_STATUS

from .conftest import ANALYSIS, FakeAnalyzer

if TYPE_CHECKING:
    from music_assistant.providers.smart_fades.remote import RemoteSmartFadesProvider

FORMAT = AudioFormat(
    content_type=ContentType.PCM_S16LE, sample_rate=44100, bit_depth=16, channels=2
)
# one second of silence in FORMAT
PCM = bytes(44100 * 2 * 2)

MakeProvider = Callable[..., Awaitable["RemoteSmartFadesProvider"]]


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry a failed upload straight away."""
    monkeypatch.setattr(remote, "ANALYZE_RETRY_DELAY", 0)


def _streamdetails() -> MagicMock:
    details = MagicMock()
    details.uri = "library://track/1"
    details.media_type = MediaType.TRACK
    return details


async def _analyze(provider: RemoteSmartFadesProvider) -> AudioAnalysisData | None:
    """Stream one second of audio through the provider's hooks and finalize it."""
    if not await provider._start_analysis("s1", _streamdetails(), FORMAT):
        return None
    await provider.process_pcm_chunk("s1", PCM)
    return await provider._finalize("s1")


async def test_track_is_analyzed_by_the_worker(
    make_provider: MakeProvider, worker_url: str, analyzer: FakeAnalyzer
) -> None:
    """The track reaches the worker as FLAC at its sample rate, and its analysis comes back."""
    provider = await make_provider(worker_url)

    analysis = await _analyze(provider)

    assert analysis == AudioAnalysisData.from_dict(ANALYSIS)
    flac, sample_rate = analyzer.received[0]
    assert flac.startswith(b"fLaC")
    assert sample_rate == 44100


async def test_failed_analysis_is_reported_as_such(
    make_provider: MakeProvider, worker_url: str, analyzer: FakeAnalyzer
) -> None:
    """A failure of the analysis itself is raised, so it is recorded as a local one would be."""
    analyzer.failure = "no rhythmic beat detected"
    provider = await make_provider(worker_url)

    with pytest.raises(AudioAnalysisError, match="no rhythmic beat detected"):
        await _analyze(provider)


async def test_unreachable_worker_skips_the_track(
    make_provider: MakeProvider, caplog: pytest.LogCaptureFixture
) -> None:
    """An unreachable worker declines the track, and says why once."""
    with caplog.at_level(logging.WARNING):
        provider = await make_provider("http://127.0.0.1:9")
        assert not await provider._start_analysis("s1", _streamdetails(), FORMAT)
        assert not await provider._start_analysis("s2", _streamdetails(), FORMAT)

    warnings = [r for r in caplog.records if "can't be used" in r.getMessage()]
    assert len(warnings) == 1
    assert "can't reach the worker" in warnings[0].getMessage()


async def test_wrong_token_skips_the_track(make_provider: MakeProvider, worker_url: str) -> None:
    """A worker that rejects the token declines the track."""
    provider = await make_provider(worker_url, token="wrong")

    assert not await provider._start_analysis("s1", _streamdetails(), FORMAT)
    assert provider._worker_error == "the worker rejected the token"


async def test_other_analysis_version_skips_the_track(make_provider: MakeProvider) -> None:
    """A worker of another analysis version is not used, so no mismatched analysis is stored."""

    async def info(_request: web.Request) -> web.Response:
        return web.json_response({"analysis_version": ANALYSIS_VERSION + 1})

    app = web.Application()
    app.router.add_get("/v1/info", info)
    async with TestServer(app) as server:
        provider = await make_provider(str(server.make_url("")))
        assert not await provider._start_analysis("s1", _streamdetails(), FORMAT)

    assert provider._worker_error is not None
    assert f"version {ANALYSIS_VERSION + 1}" in provider._worker_error


async def test_server_error_is_retried_once_then_skipped(
    make_provider: MakeProvider, worker_url: str
) -> None:
    """A worker that fails twice leaves the track unanalyzed, with no failure recorded."""
    provider = await make_provider(worker_url)
    assert await provider._start_analysis("s1", _streamdetails(), FORMAT)
    await provider.process_pcm_chunk("s1", PCM)
    calls = 0

    async def failing_analyze(_request: web.Request) -> web.Response:
        nonlocal calls
        calls += 1
        raise web.HTTPServiceUnavailable

    app = web.Application()
    app.router.add_post("/v1/analyze", failing_analyze)
    async with TestServer(app) as server:
        provider._url = str(server.make_url(""))
        assert await provider._finalize("s1") is None

    assert calls == 2
    assert provider._worker_error == "the worker answered HTTP 503"


async def test_cancel_stops_the_encoder(make_provider: MakeProvider, worker_url: str) -> None:
    """A cancelled track is never sent."""
    provider = await make_provider(worker_url)
    assert await provider._start_analysis("s1", _streamdetails(), FORMAT)

    await provider.cancel("s1")

    assert await provider._finalize("s1") is None


async def test_status_shows_the_worker(make_provider: MakeProvider, worker_url: str) -> None:
    """The settings' status line says which worker is used and what it reported."""
    provider = await make_provider(worker_url)

    entries = {entry.key: entry for entry in await provider.get_config_entries()}
    where, status = entries[CONF_ANALYSIS_STATUS].translation_params
    assert where == f"remote worker {worker_url}"
    assert status.startswith(
        f"Available: remote worker ready (protocol 1.0, analysis version {ANALYSIS_VERSION}, "
        "built from Music Assistant "
    )
