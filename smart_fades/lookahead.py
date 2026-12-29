"""
Look-ahead: analyse the next queued track while the current one plays.

A smart fade needs both tracks analysed, and analysis rides on a track's audio buffer.
Music Assistant only prepares the next track's buffer when the current one nears its
end, which is too late for a remote analysis. This asks Music Assistant to prepare it
early instead, through the same call it uses itself, so the track is still downloaded
once: playback reuses that buffer, and the analysis attached to every new buffer runs
while the current track plays.

Only Music Assistant APIs are used, nothing in it is changed. They are internal, so each
is checked when look-ahead starts; if one is missing, look-ahead stays off with a logged
reason and tracks are analysed as they play, as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from typing import TYPE_CHECKING, Any, Final

from music_assistant_models.enums import MediaType, PlaybackState

if TYPE_CHECKING:
    import logging
    from collections.abc import Callable

    from music_assistant.mass import MusicAssistant

# How often the queues are looked at.
POLL_SECONDS: Final = 10.0
# How far into the current track before its successor is prepared, so the current
# track's own download and analysis have the network and the worker to themselves.
START_AFTER_SECONDS: Final = 15.0


class LookAhead:
    """Prepares the next queued track's audio early, so it is analysed before the fade."""

    def __init__(
        self,
        mass: MusicAssistant,
        logger: Callable[[], logging.Logger],
        aa_domain: str,
        analysis_version: int,
        backend_ok: Callable[[], bool],
    ) -> None:
        """
        Initialize look-ahead; call ``start`` to run it.

        :param mass: The Music Assistant instance.
        :param logger: Returns the Smart Fades provider's logger, which Music Assistant
            renames once the provider has loaded, so it is looked up on each use.
        :param aa_domain: Domain the analyses are stored under.
        :param analysis_version: Analysis version a stored analysis must have to count.
        :param backend_ok: Whether the analysis backend is currently available.
        """
        self._mass = mass
        self._get_logger = logger
        self._aa_domain = aa_domain
        self._analysis_version = analysis_version
        self._backend_ok = backend_ok
        self._task: asyncio.Task[None] | None = None
        # per queue: the next item already prepared ahead
        self._prepared: dict[str, str] = {}
        # per queue: why look-ahead last did nothing for it
        self._reasons: dict[str, str | None] = {}

    @property
    def _logger(self) -> logging.Logger:
        return self._get_logger()

    def start(self) -> bool:
        """Start look-ahead; return False (and log why) when Music Assistant lacks an API."""
        if missing := self._missing_apis():
            self._logger.warning(
                "Smart Fades look-ahead is off: this Music Assistant version lacks %s. "
                "Tracks are analysed as they play instead.",
                ", ".join(missing),
            )
            return False
        self._task = asyncio.create_task(self._run(), name="smart_fades_lookahead")
        self._logger.info("Smart Fades look-ahead is on: the next queued track is analysed early")
        return True

    async def stop(self) -> None:
        """Stop look-ahead."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._prepared.clear()
        self._reasons.clear()

    def _missing_apis(self) -> list[str]:
        queues = self._mass.player_queues
        streams = self._mass.streams
        wanted: list[tuple[str, Any, str, tuple[str, ...]]] = [
            ("player_queues.all", queues, "all", ()),
            ("player_queues.get_next_item", queues, "get_next_item", ("queue_id", "cur_index")),
            ("player_queues.get_playback_protocol", queues, "get_playback_protocol", ("queue_id",)),
            (
                "player_queues.prepare_next_audio_buffer",
                queues,
                "prepare_next_audio_buffer",
                ("queue_id", "queue_item_id"),
            ),
            ("streams.get_crossfade_mode", streams, "get_crossfade_mode", ("queue",)),
            (
                "streams.audio_analysis.get_audio_analysis_version",
                getattr(streams, "audio_analysis", None),
                "get_audio_analysis_version",
                ("item_id", "provider_instance_id_or_domain", "aa_provider_domain"),
            ),
        ]
        missing = []
        for name, owner, attr, params in wanted:
            func = getattr(owner, attr, None)
            if not callable(func):
                missing.append(name)
                continue
            try:
                found = list(inspect.signature(func).parameters)
            except (TypeError, ValueError):
                continue
            # get_next_item's second parameter has been renamed before; only its position matters
            if attr == "get_next_item":
                if len(found) < 2:
                    missing.append(name)
            elif not all(p in found for p in params):
                missing.append(name)
        return missing

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            if not self._backend_ok():
                continue
            for queue in list(self._mass.player_queues.all()):
                try:
                    await self._check_queue(queue)
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001 - look-ahead must never break playback
                    self._logger.debug(
                        "Look-ahead skipped queue %s: %s", queue.display_name, err, exc_info=True
                    )

    async def _check_queue(self, queue: Any) -> None:
        reason = await self._look_ahead(queue)
        # say why a playing queue is not looked ahead for, once per change, for debugging
        if reason != self._reasons.get(queue.queue_id):
            self._reasons[queue.queue_id] = reason
            if reason is not None:
                self._logger.debug("Look-ahead on %s: %s", queue.display_name, reason)

    async def _look_ahead(self, queue: Any) -> str | None:
        """Prepare the queue's next track if it needs it; return why not, None if idle."""
        current = queue.current_item
        if queue.state != PlaybackState.PLAYING or current is None:
            return None
        if (queue.elapsed_time or 0) < START_AFTER_SECONDS:
            return None
        if (why := self._why_no_smart_fade(queue)) is not None:
            return why
        next_item = self._mass.player_queues.get_next_item(queue.queue_id, current.queue_item_id)
        if next_item is None or next_item.queue_item_id == current.queue_item_id:
            return "no next track"
        if next_item.media_type != MediaType.TRACK or not next_item.duration:
            return f"{next_item.name} is not a track with a known duration"
        details = next_item.streamdetails
        # radio and live sources are no tracks with a duration, so they never get this far;
        # is_realtime is no sign of one: YouTube Music sets it for every (throttled) track
        if details is not None and details.media_type != MediaType.TRACK:
            return f"{next_item.name} is not a track"
        if details is not None and (buffer := details.buffer) is not None and buffer.is_valid():
            # checking validity counts as use, which keeps an unread buffer from timing out
            # before the transition reaches it
            return f"{next_item.name} is buffered (kept alive until the fade)"
        if self._prepared.get(queue.queue_id) == next_item.queue_item_id:
            # prepared already and since released (skipped, or timed out): leave it to playback
            return f"{next_item.name} was prepared already"
        self._prepared[queue.queue_id] = next_item.queue_item_id
        if await self._is_analysed(next_item):
            return f"{next_item.name} is analysed already"
        # no need to wait for the stream details: in flow mode Music Assistant can load them
        # only a minute before the fade, and this call loads them itself before buffering
        self._logger.debug(
            "Look-ahead: preparing %s on %s so it is analysed before the fade",
            next_item.name,
            queue.display_name,
        )
        self._mass.player_queues.prepare_next_audio_buffer(queue.queue_id, current.queue_item_id)
        return None

    async def _is_analysed(self, item: Any) -> bool:
        """Return whether the queue item has an analysis at the current version."""
        # where the audio will come from is known once the stream details are loaded;
        # before that, any of the track's sources with an analysis will do, since Music
        # Assistant picks the same source again unless that one has become unavailable
        if (details := item.streamdetails) is not None:
            candidates = [(details.item_id, details.provider)]
        else:
            mappings = getattr(getattr(item, "media_item", None), "provider_mappings", None) or ()
            candidates = [
                (m.item_id, m.provider_instance) for m in mappings if getattr(m, "available", True)
            ]
        for item_id, provider in candidates:
            stored = await self._mass.streams.audio_analysis.get_audio_analysis_version(
                item_id, provider, self._aa_domain
            )
            if stored == self._analysis_version:
                return True
        return False

    def _why_no_smart_fade(self, queue: Any) -> str | None:
        mode = self._mass.streams.get_crossfade_mode(queue)
        if getattr(mode, "value", mode) != "smart_crossfade":
            return f"crossfade mode is {getattr(mode, 'value', mode)}"
        protocol = self._mass.player_queues.get_playback_protocol(queue.queue_id)
        # a player that plays track by track never fades, so there is nothing to prepare for;
        # like Music Assistant, only a known playback method rules crossfading out
        if protocol is not None and not getattr(protocol, "mixes_item_boundaries", True):
            return "its player plays track by track, without crossfades"
        return None
