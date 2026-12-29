"""Tests for setting up Smart Fades: the provider class, and its settings, per setting."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from music_assistant_models.errors import UnsupportedSystemError

from music_assistant.providers import smart_fades
from music_assistant.providers.smart_fades.constants import (
    ANALYZE_ON_LOCAL,
    ANALYZE_ON_REMOTE,
    CONF_ANALYSIS_STATUS,
    CONF_ANALYZE_ON,
    CONF_WORKER_URL,
)
from music_assistant.providers.smart_fades.remote import RemoteSmartFadesProvider
from music_assistant.providers.smart_fades.unsupported import UnsupportedSmartFadesProvider

from .conftest import make_mass_and_config


@pytest.fixture
def hardware_check(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Replace the hardware check, which by default refuses this machine."""
    check = AsyncMock(side_effect=UnsupportedSystemError("at least 4GB of RAM is required"))
    monkeypatch.setattr(smart_fades, "verify_system_meets_requirements", check)
    return check


async def _setup(values: dict[str, Any]) -> Any:
    mass, config = make_mass_and_config(values)
    manifest = MagicMock()
    manifest.domain = "smart_fades"
    return await smart_fades.setup(mass, manifest, config)


async def test_remote_skips_the_hardware_check(hardware_check: AsyncMock) -> None:
    """With a remote worker, this machine's hardware is never checked."""
    provider = await _setup({CONF_ANALYZE_ON: ANALYZE_ON_REMOTE})

    assert isinstance(provider, RemoteSmartFadesProvider)
    hardware_check.assert_not_awaited()


@pytest.mark.usefixtures("hardware_check")
@pytest.mark.parametrize("values", [{}, {CONF_ANALYZE_ON: ANALYZE_ON_LOCAL}])
async def test_unsupported_hardware_still_loads(values: dict[str, Any]) -> None:
    """Hardware that can't analyze locally doesn't fail the setup, but declines every track."""
    provider = await _setup(values)

    assert isinstance(provider, UnsupportedSmartFadesProvider)
    assert not await provider._start_analysis("s1", MagicMock(), MagicMock())
    entries = {entry.key: entry for entry in await provider.get_config_entries()}
    assert CONF_ANALYZE_ON in entries
    status = entries[CONF_ANALYSIS_STATUS].translation_params
    assert status == [
        "this machine",
        "Unavailable: this machine cannot run Smart Fades: at least 4GB of RAM is required",
    ]


@pytest.mark.usefixtures("hardware_check")
async def test_settings_are_the_same_for_every_class() -> None:
    """Whatever does the analysis, the same settings are shown."""
    unsupported = await _setup({})
    remote = await _setup({CONF_ANALYZE_ON: ANALYZE_ON_REMOTE})

    keys = [entry.key for entry in await unsupported.get_config_entries()]
    assert keys == [entry.key for entry in await remote.get_config_entries()]
    assert CONF_WORKER_URL in keys


@pytest.mark.usefixtures("hardware_check")
async def test_resource_warning_only_for_local() -> None:
    """The hardware warning is hidden when a remote worker analyzes."""
    remote = await _setup({CONF_ANALYZE_ON: ANALYZE_ON_REMOTE})

    entries = {entry.key: entry for entry in await remote.get_config_entries()}
    assert entries["resource_warning"].hidden
