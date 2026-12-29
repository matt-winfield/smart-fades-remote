"""The settings of Smart Fades, the same whichever provider class does the analysis."""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType

from music_assistant.helpers.util import system_meets_requirements

from . import RECOMMENDED_CPU_CORES, RECOMMENDED_RAM_GB
from .constants import (
    ANALYZE_ON_LOCAL,
    ANALYZE_ON_REMOTE,
    CONF_ANALYSIS_STATUS,
    CONF_ANALYZE_ON,
    CONF_LOOK_AHEAD,
    CONF_WORKER_TOKEN,
    CONF_WORKER_URL,
)

if TYPE_CHECKING:
    from music_assistant.models.provider import Provider


def smart_fades_config_entries(
    provider: Provider, where: str, status: str
) -> tuple[ConfigEntry, ...]:
    """
    Return the Smart Fades settings.

    Changing where to analyze, or the worker, reloads the provider, and setup() then
    picks the provider class for the new settings.

    :param provider: The Smart Fades provider the settings are for.
    :param where: Where the analysis runs, e.g. "this machine".
    :param status: Whether analysis can run right now, and why (not).
    """
    analyze_on = provider.get_config_value(CONF_ANALYZE_ON, ANALYZE_ON_LOCAL)
    return (
        ConfigEntry(
            key="resource_warning",
            type=ConfigEntryType.ALERT,
            required=False,
            hidden=analyze_on != ANALYZE_ON_LOCAL
            or system_meets_requirements(
                min_memory_gb=RECOMMENDED_RAM_GB, min_cpu_cores=RECOMMENDED_CPU_CORES
            ),
        ),
        ConfigEntry(
            key=CONF_ANALYZE_ON,
            type=ConfigEntryType.STRING,
            default_value=ANALYZE_ON_LOCAL,
            required=True,
            options=[ConfigValueOption(ANALYZE_ON_LOCAL), ConfigValueOption(ANALYZE_ON_REMOTE)],
            requires_reload=True,
        ),
        ConfigEntry(
            key=CONF_WORKER_URL,
            type=ConfigEntryType.STRING,
            required=False,
            depends_on=CONF_ANALYZE_ON,
            depends_on_value=ANALYZE_ON_REMOTE,
            requires_reload=True,
        ),
        ConfigEntry(
            key=CONF_WORKER_TOKEN,
            type=ConfigEntryType.SECURE_STRING,
            required=False,
            depends_on=CONF_ANALYZE_ON,
            depends_on_value=ANALYZE_ON_REMOTE,
            requires_reload=True,
        ),
        ConfigEntry(
            key=CONF_LOOK_AHEAD,
            type=ConfigEntryType.BOOLEAN,
            default_value=True,
            required=False,
            depends_on=CONF_ANALYZE_ON,
            depends_on_value=ANALYZE_ON_REMOTE,
            requires_reload=True,
        ),
        ConfigEntry(
            key=CONF_ANALYSIS_STATUS,
            type=ConfigEntryType.LABEL,
            required=False,
            translation_params=[where, status],
        ),
    )
