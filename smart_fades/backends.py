"""Analysis backends for Smart Fades: where the analysis runs."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from music_assistant.helpers.util import import_module_in_thread, verify_system_meets_requirements

if TYPE_CHECKING:
    import logging

    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant

    from .provider import SmartFadesProvider

# A failed model load (e.g. the Beat This checkpoint download) is retried after this long.
LOCAL_RETRY_SECONDS = 600.0


@dataclass(frozen=True, slots=True)
class Availability:
    """Whether a backend can analyze right now, and why (not)."""

    ok: bool
    reason: str


class AnalysisBackend(ABC):
    """Where Smart Fades analysis runs."""

    name: str

    @abstractmethod
    async def is_available(self, *, force: bool = False) -> Availability:
        """
        Return whether this backend can analyze right now.

        :param force: Check again instead of returning a cached answer.
        """

    @abstractmethod
    def describe(self) -> str:
        """Return a short human-readable description of this backend."""

    @property
    @abstractmethod
    def last_availability(self) -> Availability | None:
        """Return the last availability this backend reported, without checking again."""

    async def close(self) -> None:
        """Release the backend's resources."""
        return


class LocalBackend(AnalysisBackend):
    """Analysis on this machine, by the unmodified upstream Smart Fades provider."""

    name = "local"

    def __init__(
        self,
        mass: MusicAssistant,
        manifest: ProviderManifest,
        config: ProviderConfig,
        supported_features: set[ProviderFeature],
        logger: logging.Logger,
        *,
        min_memory_gb: float,
        min_cpu_cores: int,
    ) -> None:
        """Initialize the backend; nothing heavy is imported until it is first checked."""
        self._mass = mass
        self._manifest = manifest
        self._config = config
        self._supported_features = supported_features
        self._logger = logger
        self._min_memory_gb = min_memory_gb
        self._min_cpu_cores = min_cpu_cores
        self._inner: SmartFadesProvider | None = None
        self._last: Availability | None = None
        self._checked_at = 0.0
        self._hardware_ok: bool | None = None

    @property
    def inner(self) -> SmartFadesProvider | None:
        """Return the upstream provider doing the work, once it is loaded."""
        return self._inner

    @property
    def last_availability(self) -> Availability | None:
        """Return the last availability this backend reported."""
        return self._last

    def describe(self) -> str:
        """Return a short description of this backend."""
        return "this machine"

    async def is_available(self, *, force: bool = False) -> Availability:
        """Check the hardware once, then load the models, retrying a failed load later."""
        if self._inner is not None:
            return cast("Availability", self._last)
        if self._hardware_ok is False:
            # hardware does not change while running
            return cast("Availability", self._last)
        if (
            not force
            and self._last is not None
            and time.monotonic() - self._checked_at < LOCAL_RETRY_SECONDS
        ):
            return self._last
        self._checked_at = time.monotonic()
        try:
            await verify_system_meets_requirements(
                feature_name="Smart Fades",
                min_memory_gb=self._min_memory_gb,
                min_cpu_cores=self._min_cpu_cores,
                require_ml_inference=True,
            )
        except Exception as err:  # noqa: BLE001 - any refusal makes this backend unavailable
            self._hardware_ok = False
            self._last = Availability(False, f"this machine cannot run Smart Fades: {err}")
            return self._last
        self._hardware_ok = True
        try:
            module: Any = await import_module_in_thread(
                ".provider", "music_assistant.providers.smart_fades"
            )
            inner = module.SmartFadesProvider(
                self._mass, self._manifest, self._config, self._supported_features
            )
            await inner.handle_async_init()
        except Exception as err:  # noqa: BLE001 - e.g. the model download failed; retried later
            self._last = Availability(False, f"could not load the analysis models: {err}")
            return self._last
        self._inner = inner
        self._last = Availability(True, "analyzing on this machine")
        return self._last
