"""Smart Fades audio analysis provider, with the analysis done locally or on a remote worker."""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.errors import UnsupportedSystemError

from music_assistant.helpers.util import system_meets_requirements

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant

    from .facade import SmartFadesFacade

SUPPORTED_FEATURES: set[ProviderFeature] = set()

# Smart Fades runs on-device ML (torch) inference; gate it to capable hardware.
# 4GB nominal, matching the Balanced buffer threshold (the minimum buffer smart crossfade
# needs). The gate applies meets_memory_target()'s tolerance, so a genuine 4GB host (which
# reports ~3.8GB after the kernel/firmware reservation) still passes.
MIN_RAM_GB = 4.0
MIN_CPU_CORES = 2
# Below the recommended thresholds the provider still runs, but we surface an
# informational notice (see get_config_entries) as it may be tight under load.
RECOMMENDED_RAM_GB = 6.0
RECOMMENDED_CPU_CORES = 4


async def setup(
    mass: MusicAssistant,
    manifest: ProviderManifest,
    config: ProviderConfig,
    *,
    auto_setup: bool = False,
) -> SmartFadesFacade:
    """
    Set up the Smart Fades provider.

    Setup always succeeds for a provider the user added, so its settings can be reached
    on any hardware: the hardware gate now lives in the local backend's availability check,
    which the facade consults before each track.
    """
    if auto_setup and not system_meets_requirements(
        min_memory_gb=RECOMMENDED_RAM_GB, min_cpu_cores=RECOMMENDED_CPU_CORES
    ):
        # unchanged from upstream: never enable Smart Fades automatically on modest hardware
        msg = (
            f"Smart Fades is not enabled automatically below the recommended hardware "
            f"({RECOMMENDED_RAM_GB:.0f}GB RAM, {RECOMMENDED_CPU_CORES} CPU cores)"
        )
        raise UnsupportedSystemError(msg)
    # the facade never imports torch; the local backend imports provider.py when it is used
    from .facade import SmartFadesFacade  # noqa: PLC0415

    return SmartFadesFacade(
        mass,
        manifest,
        config,
        SUPPORTED_FEATURES,
        min_memory_gb=MIN_RAM_GB,
        min_cpu_cores=MIN_CPU_CORES,
        recommended_memory_gb=RECOMMENDED_RAM_GB,
        recommended_cpu_cores=RECOMMENDED_CPU_CORES,
    )
