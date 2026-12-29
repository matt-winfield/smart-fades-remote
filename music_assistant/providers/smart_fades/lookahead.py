"""
Look-ahead for remote analysis: have the next queued track analyzed before its fade.

A smart fade needs both tracks analyzed, and analysis runs on a track's audio buffer as
it fills. Music Assistant prepares the next track's buffer only shortly before the fade,
which leaves a remote worker too little time to analyze it. Look-ahead asks for that
buffer early instead, with the same call Music Assistant uses itself, so the track is
still downloaded once: playback reuses the buffer, and its analysis runs meanwhile.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Final

from music_assistant_models.enums import CrossfadeMode, MediaType, PlaybackState

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant_models.player_queue import PlayerQueue
    from music_assistant_models.queue_item import QueueItem

    from .remote import RemoteSmartFadesProvider

# How often the queues are looked at.
POLL_SECONDS: Final = 10.0
# How long after the stream starts a track before the track after it is prepared, so the
# streamed track's own download and analysis go first.
START_AFTER_SECONDS: Final = 15.0


class LookAhead:
    """Prepares the next queued track's audio early, so it is analyzed before the fade."""

    def __init__(
        self, provider: RemoteSmartFadesProvider, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """
        Initialize look-ahead; call ``start`` to run it.

        :param provider: The provider the tracks are analyzed by.
        :param clock: Monotonic clock, replaceable in tests.
        """
        self._provider = provider
        self._mass = provider.mass
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        # per queue: the item its stream produces, and since when
        self._streaming: dict[str, tuple[str, float]] = {}
        # per queue: the next item already prepared
        self._prepared: dict[str, str] = {}
        # per queue: why look-ahead last did nothing, logged when it changes
        self._reasons: dict[str, str | None] = {}

    def start(self) -> None:
        """Start looking ahead."""
        self._task = asyncio.create_task(self._run(), name="smart_fades_look_ahead")

    async def stop(self) -> None:
        """Stop looking ahead."""
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def check_queue(self, queue: PlayerQueue) -> None:
        """Prepare the queue's next track if it needs it, logging why not when that changes."""
        reason = await self._look_ahead(queue)
        if reason != self._reasons.get(queue.queue_id):
            self._reasons[queue.queue_id] = reason
            if reason is not None:
                self._provider.logger.debug("Look-ahead on %s: %s", queue.display_name, reason)

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            if not self._provider.worker_usable:
                continue
            for queue in self._mass.player_queues.all():
                try:
                    await self.check_queue(queue)
                except Exception as err:
                    # look-ahead must never break playback
                    self._provider.logger.debug(
                        "Look-ahead skipped %s: %s", queue.display_name, err, exc_info=err
                    )

    async def _look_ahead(self, queue: PlayerQueue) -> str | None:
        """Prepare the queue's next track if it needs it; return why not, or None when idle."""
        if queue.state != PlaybackState.PLAYING or queue.current_item is None:
            self._streaming.pop(queue.queue_id, None)
            return None
        if (reason := self._why_no_smart_fade(queue)) is not None:
            return reason
        # The fade is planned when the stream reaches the end of the item it produces, which
        # can run a minute or more ahead of what is heard (on players that buffer a lot),
        # so look-ahead follows the streamed item, not the current one.
        streamed = self._streamed_item(queue)
        since = self._streaming.get(queue.queue_id)
        if since is None or since[0] != streamed.queue_item_id:
            self._streaming[queue.queue_id] = (streamed.queue_item_id, self._clock())
            return None
        if self._clock() - since[1] < START_AFTER_SECONDS:
            return None
        # preparing replaces a preparation in progress, so wait until the streamed item's is done
        details = streamed.streamdetails
        if details is None or details.buffer is None or not details.buffer.is_valid():
            return f"waiting for the audio of {streamed.name}"
        next_item = self._mass.player_queues.get_next_item(queue.queue_id, streamed.queue_item_id)
        if next_item is None or next_item.queue_item_id == streamed.queue_item_id:
            return "no next track"
        if next_item.media_type != MediaType.TRACK or not next_item.duration:
            return f"{next_item.name} is not a track with a known duration"
        details = next_item.streamdetails
        if details is not None and details.buffer is not None and details.buffer.is_valid():
            # checking counts as use, which keeps the buffer from expiring before the fade
            return f"{next_item.name} is prepared (kept until the fade)"
        if self._prepared.get(queue.queue_id) == next_item.queue_item_id:
            # prepared before and released since (skipped, or expired): leave it to playback
            return f"{next_item.name} was prepared already"
        self._prepared[queue.queue_id] = next_item.queue_item_id
        if await self._is_analyzed(next_item):
            return f"{next_item.name} is analyzed already"
        self._provider.logger.debug(
            "Look-ahead: preparing %s on %s, to analyze it before the fade",
            next_item.name,
            queue.display_name,
        )
        # no need to wait for the item's stream details: this loads them itself
        self._mass.player_queues.prepare_next_audio_buffer(queue.queue_id, streamed.queue_item_id)
        return None

    def _why_no_smart_fade(self, queue: PlayerQueue) -> str | None:
        """Return why the queue won't smart-fade into its next track, or None if it will."""
        mode = self._mass.streams.get_crossfade_mode(queue)
        if mode != CrossfadeMode.SMART_CROSSFADE:
            return f"the crossfade mode is {mode.value}"
        protocol = self._mass.player_queues.get_playback_protocol(queue.queue_id)
        if protocol is not None and not protocol.mixes_item_boundaries:
            return "its player plays track by track, without crossfades"
        return None

    def _streamed_item(self, queue: PlayerQueue) -> QueueItem:
        """Return the item the queue's stream produces: the one in the player's buffer."""
        index = queue.index_in_buffer if queue.index_in_buffer is not None else queue.current_index
        item = self._mass.player_queues.get_item(queue.queue_id, index)
        return item or queue.current_item  # type: ignore[return-value]

    async def _is_analyzed(self, item: QueueItem) -> bool:
        """Return whether the item has an analysis of the current version stored."""
        # Before its stream details load, the source the audio will come from isn't known.
        # Any of the track's sources will do: the same one is picked again unless it has
        # become unavailable.
        if (details := item.streamdetails) is not None:
            sources = [(details.item_id, details.provider)]
        else:
            mappings = item.media_item.provider_mappings if item.media_item is not None else ()
            sources = [(m.item_id, m.provider_instance) for m in mappings if m.available]
        for item_id, provider in sources:
            version = await self._mass.streams.audio_analysis.get_audio_analysis_version(
                item_id, provider, self._provider.domain
            )
            if version == self._provider.analysis_version:
                return True
        return False
