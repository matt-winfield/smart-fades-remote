"""Tests for the Smart Fades analysis worker's HTTP API."""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant.providers.smart_fades.constants import (
    ANALYSIS_VERSION,
    HEADER_ANALYSIS_VERSION,
    HEADER_SAMPLE_RATE,
)

if TYPE_CHECKING:
    import aiohttp

from .conftest import ANALYSIS, TOKEN, FakeAnalyzer

AUTH = {"Authorization": f"Bearer {TOKEN}"}
ANALYZE_HEADERS = {
    **AUTH,
    HEADER_ANALYSIS_VERSION: str(ANALYSIS_VERSION),
    HEADER_SAMPLE_RATE: "44100",
}


async def test_info_needs_the_token(http_session: aiohttp.ClientSession, worker_url: str) -> None:
    """Every request needs the token; with it, the worker says which analysis it produces."""
    async with http_session.get(f"{worker_url}/v1/info") as resp:
        assert resp.status == 401
    async with http_session.get(f"{worker_url}/v1/info", headers=AUTH) as resp:
        assert (await resp.json())["analysis_version"] == ANALYSIS_VERSION


async def test_analyze_returns_the_analysis(
    http_session: aiohttp.ClientSession, worker_url: str, analyzer: FakeAnalyzer
) -> None:
    """The audio and sample rate reach the analyzer, and its analysis is returned."""
    async with http_session.post(
        f"{worker_url}/v1/analyze", data=b"fLaC...", headers=ANALYZE_HEADERS
    ) as resp:
        assert resp.status == 200
        assert await resp.json() == {"analysis": ANALYSIS}
    assert analyzer.received == [(b"fLaC...", 44100)]


async def test_analyze_refuses_another_analysis_version(
    http_session: aiohttp.ClientSession, worker_url: str, analyzer: FakeAnalyzer
) -> None:
    """A client expecting another analysis version is refused before anything is analyzed."""
    headers = {**ANALYZE_HEADERS, HEADER_ANALYSIS_VERSION: str(ANALYSIS_VERSION + 1)}
    async with http_session.post(f"{worker_url}/v1/analyze", data=b"x", headers=headers) as resp:
        assert resp.status == 409
    assert analyzer.received == []


async def test_analysis_failure_is_422(
    http_session: aiohttp.ClientSession, worker_url: str, analyzer: FakeAnalyzer
) -> None:
    """A failure of the analysis itself is answered with 422 and its reason."""
    analyzer.failure = "no rhythmic beat detected"
    async with http_session.post(
        f"{worker_url}/v1/analyze", data=b"x", headers=ANALYZE_HEADERS
    ) as resp:
        assert resp.status == 422
        assert await resp.json() == {"error": "no rhythmic beat detected"}
