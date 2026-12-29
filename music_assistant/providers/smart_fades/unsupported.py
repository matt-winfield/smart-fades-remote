"""
Smart Fades on a machine that can't analyze locally.

Set up instead of SmartFadesProvider when local analysis is chosen but this machine does
not meet the requirements. The provider still loads, so its settings can be opened and a
remote worker chosen, but it declines every track, which then gets a standard crossfade.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.enums import MediaType

from music_assistant.models.audio_analysis_provider import AudioAnalysisProvider

from .config import smart_fades_config_entries
from .constants import ANALYSIS_VERSION

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ConfigEntry, ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.media_items import AudioFormat
    from music_assistant_models.provider import ProviderManifest
    from music_assistant_models.streamdetails import StreamDetails

    from music_assistant.mass import MusicAssistant
    from music_assistant.models.audio_analysis import AudioAnalysisData


class UnsupportedSmartFadesProvider(AudioAnalysisProvider):
    """Smart Fades set to analyze on a machine that can't: declines every track."""

    analysis_version = ANALYSIS_VERSION
    media_types = frozenset({MediaType.TRACK})

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature],
        reason: str,
    ) -> None:
        """
        Initialize the provider.

        :param reason: Why this machine can't analyze.
        """
        super().__init__(mass, manifest, config, supported_features)
        self._reason = reason

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the Smart Fades settings."""
        return smart_fades_config_entries(
            self,
            "this machine",
            f"Unavailable: this machine cannot run Smart Fades: {self._reason}",
        )

    async def handle_async_init(self) -> None:
        """Say once why tracks won't be analyzed."""
        self.logger.warning(
            "Smart Fades can't analyze on this machine, so tracks get a standard crossfade. "
            "Choose a remote worker in its settings to analyze elsewhere. %s",
            self._reason,
        )

    async def process_pcm_chunk(self, session_id: str, pcm_chunk: bytes) -> None:
        """Do nothing: no session is ever started."""

    async def _start_analysis(
        self, session_id: str, streamdetails: StreamDetails, audio_format: AudioFormat
    ) -> bool:
        """Decline the track."""
        return False

    async def _finalize(self, session_id: str) -> AudioAnalysisData | None:
        """Return nothing: no session is ever started."""
        return None
