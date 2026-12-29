"""Fixtures for the Smart Fades remote analysis tests: a worker and a client of it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from music_assistant.constants import CONF_LOG_LEVEL
from music_assistant.models.audio_analysis import AudioAnalysisError
from music_assistant.providers.smart_fades.constants import (
    ANALYZE_ON_REMOTE,
    CONF_ANALYZE_ON,
    CONF_LOOK_AHEAD,
    CONF_WORKER_TOKEN,
    CONF_WORKER_URL,
)
from music_assistant.providers.smart_fades.remote import RemoteSmartFadesProvider
from music_assistant.providers.smart_fades.worker import create_app

TOKEN = "test-token"
ANALYSIS = {"duration": 2.0, "bpm": 120.0, "beats": [0.0, 0.5, 1.0, 1.5]}


class FakeAnalyzer:
    """Stands in for the worker's Analyzer: answers with ANALYSIS, or with an error."""

    def __init__(self) -> None:
        """Initialize the fake."""
        self.received: list[tuple[bytes, int]] = []
        self.failure: str | None = None

    async def load(self) -> None:
        """Load nothing."""

    async def analyze(self, flac: bytes, sample_rate: int) -> dict[str, Any]:
        """Record the track and return ANALYSIS, or fail as the analysis would."""
        self.received.append((flac, sample_rate))
        if self.failure is not None:
            raise AudioAnalysisError(self.failure)
        return ANALYSIS


@pytest.fixture
def analyzer() -> FakeAnalyzer:
    """Return the worker's fake analyzer."""
    return FakeAnalyzer()


@pytest.fixture
async def worker_url(analyzer: FakeAnalyzer) -> AsyncIterator[str]:
    """Run a worker with the fake analyzer and return its URL."""
    server = TestServer(create_app(analyzer, TOKEN))  # type: ignore[arg-type]
    await server.start_server()
    yield str(server.make_url(""))
    await server.close()


@pytest.fixture
async def http_session() -> AsyncIterator[aiohttp.ClientSession]:
    """Return an HTTP session."""
    async with aiohttp.ClientSession() as session:
        yield session


def make_mass_and_config(values: dict[str, Any], http_session: Any = None) -> tuple[Any, Any]:
    """Return a mocked Music Assistant and a provider config holding the given settings."""
    mass = MagicMock()
    mass.http_session = http_session
    mass.streams.audio_analysis.get_audio_analysis_version = AsyncMock(return_value=None)
    mass.streams.audio_analysis.set_audio_analysis = AsyncMock()
    mass.streams.audio_analysis.record_analysis_failure = AsyncMock()
    mass.config.decrypt_string = MagicMock(side_effect=lambda value: value)
    config = MagicMock()
    config.instance_id = "smart_fades"
    config.values = {}
    settings = {CONF_LOG_LEVEL: "GLOBAL", **values}
    config.get_value = MagicMock(side_effect=lambda key, default=None: settings.get(key, default))
    return mass, config


@pytest.fixture
def make_provider(
    http_session: aiohttp.ClientSession,
) -> Callable[..., Awaitable[RemoteSmartFadesProvider]]:
    """Return a factory of loaded remote providers, set to the given worker URL and token."""

    async def make(url: str, token: str = TOKEN) -> RemoteSmartFadesProvider:
        mass, config = make_mass_and_config(
            {
                CONF_ANALYZE_ON: ANALYZE_ON_REMOTE,
                CONF_WORKER_URL: url,
                CONF_WORKER_TOKEN: token,
                # look-ahead has its own tests (test_lookahead.py)
                CONF_LOOK_AHEAD: False,
            },
            http_session,
        )
        manifest = MagicMock()
        manifest.domain = "smart_fades"
        provider = RemoteSmartFadesProvider(mass, manifest, config, set())
        await provider.handle_async_init()
        return provider

    return make
