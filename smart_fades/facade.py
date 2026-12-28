"""
Smart Fades provider facade: runs the analysis locally or on a remote worker.

Local mode hands every call to the unmodified upstream provider (provider.py), so it
behaves exactly as upstream Smart Fades does. Remote mode never imports torch: it encodes
each track to FLAC while it streams in and has a remote worker analyze it.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any, Final

from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import ConfigEntryType, MediaType

from music_assistant.helpers.util import system_meets_requirements
from music_assistant.models.audio_analysis import AudioAnalysisData
from music_assistant.models.audio_analysis_provider import (
    ACCUMULATING_ANALYSIS_MAX_DURATION_SECONDS,
    AudioAnalysisProvider,
)

from .backends import AnalysisBackend, Availability, LocalBackend
from .lookahead import LookAhead
from .protocol import upstream_analysis_version
from .remote import RemoteBackend, RemoteError, RemoteSession

if TYPE_CHECKING:
    from datetime import datetime

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.media_items import AudioFormat
    from music_assistant_models.provider import ProviderManifest
    from music_assistant_models.streamdetails import StreamDetails, StreamMetadata

    from music_assistant.mass import MusicAssistant

CONF_PROCESSING: Final = "processing_mode"
CONF_REMOTE_URL: Final = "remote_url"
CONF_REMOTE_TOKEN: Final = "remote_token"
CONF_STATUS: Final = "backend_status"
CONF_LOOK_AHEAD: Final = "look_ahead"
MODE_LOCAL: Final = "local"
MODE_REMOTE: Final = "remote"
# How many tracks are sent to the worker at once.
REMOTE_CONCURRENCY: Final = 2


class SmartFadesFacade(AudioAnalysisProvider):
    """Smart Fades, with the analysis done on this machine or by a remote worker."""

    analysis_version = upstream_analysis_version()
    max_analysis_duration = ACCUMULATING_ANALYSIS_MAX_DURATION_SECONDS
    media_types = frozenset({MediaType.TRACK})

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature],
        *,
        min_memory_gb: float,
        min_cpu_cores: int,
        recommended_memory_gb: float,
        recommended_cpu_cores: int,
    ) -> None:
        """Initialize the facade and pick its backend from the stored settings."""
        super().__init__(mass, manifest, config, supported_features)
        self._recommended = (recommended_memory_gb, recommended_cpu_cores)
        self.mode = str(self._raw(CONF_PROCESSING, MODE_LOCAL))
        self._local: LocalBackend | None = None
        self._remote: RemoteBackend | None = None
        self.backend: AnalysisBackend
        if self.mode == MODE_REMOTE:
            token = str(self._raw(CONF_REMOTE_TOKEN, "") or "")
            if token:
                token = mass.config.decrypt_string(token)
            self._remote = RemoteBackend(
                str(self._raw(CONF_REMOTE_URL, "") or ""), token, self.analysis_version
            )
            self.backend = self._remote
        else:
            self.mode = MODE_LOCAL
            self._local = LocalBackend(
                mass,
                manifest,
                config,
                supported_features,
                self.logger,
                min_memory_gb=min_memory_gb,
                min_cpu_cores=min_cpu_cores,
            )
            self.backend = self._local
        self._remote_sessions: dict[str, RemoteSession] = {}
        self._upload_slots = asyncio.Semaphore(REMOTE_CONCURRENCY)
        self._logged: Availability | None = None
        self._look_ahead: LookAhead | None = None

    # -- Provider lifecycle -------------------------------------------------------------

    async def handle_async_init(self) -> None:
        """Check the backend once at load (local mode loads its models here, as upstream)."""
        self._note(await self.backend.is_available(force=True))
        if self._remote is not None and bool(self._raw(CONF_LOOK_AHEAD, True)):
            self._look_ahead = LookAhead(
                self.mass,
                lambda: self.logger,
                self.manifest.domain,
                self.analysis_version,
                backend_ok=self._remote_ok,
            )
            if not self._look_ahead.start():
                self._look_ahead = None

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the settings: where to analyze, the worker, and the current status."""
        status = self.backend.last_availability
        status_text = (
            "Checking…"
            if status is None
            else f"{'Available' if status.ok else 'Unavailable'}: {status.reason}"
        )
        return (
            ConfigEntry(
                key="resource_warning",
                type=ConfigEntryType.ALERT,
                required=False,
                hidden=self.mode != MODE_LOCAL
                or system_meets_requirements(
                    min_memory_gb=self._recommended[0], min_cpu_cores=self._recommended[1]
                ),
            ),
            ConfigEntry(
                key=CONF_PROCESSING,
                type=ConfigEntryType.STRING,
                label="Where to analyze",
                description=(
                    "Analyze on this machine, or send each track to a Smart Fades worker on "
                    "another machine or in the cloud. Without a working worker, tracks get a "
                    "normal crossfade."
                ),
                default_value=MODE_LOCAL,
                required=True,
                options=[
                    ConfigValueOption(title="This machine", value=MODE_LOCAL),
                    ConfigValueOption(title="Remote worker", value=MODE_REMOTE),
                ],
                requires_reload=True,
            ),
            ConfigEntry(
                key=CONF_REMOTE_URL,
                type=ConfigEntryType.STRING,
                label="Worker URL",
                description="Base URL of the Smart Fades worker, e.g. https://worker.example.com",
                required=False,
                depends_on=CONF_PROCESSING,
                depends_on_value=MODE_REMOTE,
                requires_reload=True,
            ),
            ConfigEntry(
                key=CONF_REMOTE_TOKEN,
                type=ConfigEntryType.SECURE_STRING,
                label="Worker token",
                description="The bearer token the worker was deployed with.",
                required=False,
                depends_on=CONF_PROCESSING,
                depends_on_value=MODE_REMOTE,
                requires_reload=True,
            ),
            ConfigEntry(
                key=CONF_LOOK_AHEAD,
                type=ConfigEntryType.BOOLEAN,
                label="Analyze the next track ahead",
                description=(
                    "Analyze the next queued track while the current one plays, so the first "
                    "fade into it can be a smart one. Its audio is buffered earlier than usual "
                    "and playback reuses it, so it is still downloaded only once."
                ),
                default_value=True,
                required=False,
                depends_on=CONF_PROCESSING,
                depends_on_value=MODE_REMOTE,
                requires_reload=True,
            ),
            ConfigEntry(
                key=CONF_STATUS,
                type=ConfigEntryType.LABEL,
                label=f"Status ({self.backend.describe()}): {status_text}",
                required=False,
            ),
        )

    async def unload(self, is_removed: bool = False) -> None:
        """Unload the backend, then this provider."""
        if self._look_ahead is not None:
            await self._look_ahead.stop()
            self._look_ahead = None
        if self._local is not None and self._local.inner is not None:
            await self._local.inner.unload(is_removed)
        for session in list(self._remote_sessions.values()):
            await session.abort()
        self._remote_sessions.clear()
        await self.backend.close()
        await super().unload(is_removed)

    # -- Analysis entry points the controller calls ------------------------------------

    @property
    def has_unloadable_models(self) -> bool:  # type: ignore[override]
        """Return whether idle models can be freed (local mode only)."""
        return self._local is not None and self._local.inner is not None

    async def start_analysis(
        self, session_id: str, streamdetails: StreamDetails, audio_format: AudioFormat
    ) -> bool:
        """Start analysis of a track, if the backend can do it right now."""
        if self.mode == MODE_LOCAL:
            assert self._local is not None
            availability = await self._local.is_available()
            self._note(availability, track=streamdetails.uri)
            if self._local.inner is None:
                return False
            return await self._local.inner.start_analysis(session_id, streamdetails, audio_format)
        return await super().start_analysis(session_id, streamdetails, audio_format)

    async def process_pcm_chunk(self, session_id: str, pcm_chunk: bytes) -> None:
        """Feed a chunk of a track's PCM to the analysis."""
        if (inner := self._inner()) is not None:
            await inner.process_pcm_chunk(session_id, pcm_chunk)
            return
        if (session := self._remote_sessions.get(session_id)) is not None:
            await session.feed(pcm_chunk)

    async def finalize(self, session_id: str) -> None:
        """Finish a track's analysis and store the result."""
        if (inner := self._inner()) is not None:
            await inner.finalize(session_id)
            return
        await super().finalize(session_id)

    async def cancel(self, session_id: str) -> None:
        """Cancel a track's analysis."""
        if (inner := self._inner()) is not None:
            await inner.cancel(session_id)
            return
        if (session := self._remote_sessions.pop(session_id, None)) is not None:
            await session.abort()
        await super().cancel(session_id)

    async def abort(self, session_id: str, reason: str, retry_at: datetime | None = None) -> None:
        """Abort a track's analysis and record the failure."""
        if (inner := self._inner()) is not None:
            await inner.abort(session_id, reason, retry_at)
            return
        await super().abort(session_id, reason, retry_at)

    def running_loudness(self, session_id: str) -> tuple[float, float] | None:
        """Return loudness measured so far (local mode only)."""
        if (inner := self._inner()) is not None:
            return inner.running_loudness(session_id)
        return None

    def report_stream_metadata(self, session_id: str, stream_metadata: StreamMetadata) -> bool:
        """Report recognised stream metadata."""
        if (inner := self._inner()) is not None:
            return inner.report_stream_metadata(session_id, stream_metadata)
        return super().report_stream_metadata(session_id, stream_metadata)

    async def unload_idle_models(self) -> None:
        """Free idle models (local mode only)."""
        if (inner := self._inner()) is not None:
            await inner.unload_idle_models()

    # -- Remote mode (AudioAnalysisProvider hooks) --------------------------------------

    async def _start_analysis(
        self, session_id: str, streamdetails: StreamDetails, audio_format: AudioFormat
    ) -> bool:
        """Start encoding a track for the worker, if the worker is available."""
        assert self._remote is not None
        availability = await self._remote.is_available()
        self._note(availability, track=streamdetails.uri)
        if not availability.ok:
            return False
        session = RemoteSession(audio_format, streamdetails.uri)
        try:
            await session.start()
        except (OSError, ValueError) as err:
            self.logger.warning("Skipped analysis of %s: cannot encode it: %s", streamdetails.uri, err)
            return False
        self._remote_sessions[session_id] = session
        return True

    async def _finalize(self, session_id: str) -> AudioAnalysisData | None:
        """Send the encoded track to the worker and return its analysis."""
        assert self._remote is not None
        session = self._remote_sessions.pop(session_id, None)
        if session is None:
            return None
        flac = await session.finish()
        if not flac:
            self.logger.debug("Nothing to analyze for %s", session.item_uri)
            return None
        sent_at = time.monotonic()
        try:
            async with self._upload_slots:
                result, timings = await self._remote.analyze(
                    flac, session.audio_format, session.item_uri
                )
            analysis = self._validate(result)
        except RemoteError as err:
            reason = f"incompatible worker: {err.reason}" if err.incompatible else err.reason
            self._note(self._remote.mark_unavailable(reason), track=session.item_uri)
            return None
        last = self._remote.last_availability
        if last is None or not last.ok:
            # another track's failure marked the worker down, but this one worked
            self._note(await self._remote.is_available(force=True))
        self.logger.debug(
            "Remote analysis of %s: BPM=%.1f, %d beats, key=%s, %.1f MB sent, %.1fs round trip "
            "(worker: %s)",
            session.item_uri,
            analysis.bpm or 0.0,
            len(analysis.beats or []),
            f"{analysis.key} {analysis.mode}" if analysis.key else "unknown",
            len(flac) / 1e6,
            time.monotonic() - sent_at,
            timings,
        )
        return analysis

    # -- Helpers --------------------------------------------------------------------------

    def _inner(self) -> Any:
        return self._local.inner if self._local is not None else None

    def _remote_ok(self) -> bool:
        last = self._remote.last_availability if self._remote is not None else None
        return last is not None and last.ok

    def _raw(self, key: str, default: Any) -> Any:
        """Read a stored setting directly: this provider's own entries are not parsed into config yet."""
        return self.mass.config.get_raw_provider_config_value(self.instance_id, key, default)

    @staticmethod
    def _validate(result: dict[str, Any]) -> AudioAnalysisData:
        """Check a worker's result against the installed analysis model before it is stored."""
        try:
            analysis = AudioAnalysisData.from_dict(result)
        except Exception as err:
            msg = f"the worker's result does not fit this Music Assistant: {err}"
            raise RemoteError(msg, incompatible=True) from err
        if not analysis.duration or not analysis.bpm or analysis.beats is None:
            raise RemoteError("the worker's result has no beats", incompatible=True)
        return analysis

    def _note(self, availability: Availability, *, track: str | None = None) -> None:
        """Log availability changes once, and each skipped track at debug level."""
        previous, self._logged = self._logged, availability
        backend = self.backend.describe()
        if not availability.ok:
            if previous is None or previous.ok or previous.reason != availability.reason:
                self.logger.warning(
                    "Smart Fades analysis is unavailable (%s): %s. Tracks get a normal "
                    "crossfade until it is available again.",
                    backend,
                    availability.reason,
                )
            if track:
                self.logger.debug("Skipped analysis of %s: %s", track, availability.reason)
        elif previous is not None and not previous.ok:
            self.logger.info("Smart Fades analysis is available again (%s): %s", backend, availability.reason)
        elif previous is None:
            self.logger.info("Smart Fades analysis (%s): %s", backend, availability.reason)
