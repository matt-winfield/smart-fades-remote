"""Tests for Smart Fades look-ahead: preparing the next queued track early."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from music_assistant_models.enums import CrossfadeMode, MediaType, PlaybackState

from music_assistant.providers.smart_fades.constants import ANALYSIS_VERSION
from music_assistant.providers.smart_fades.lookahead import LookAhead


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        """Start at an arbitrary time."""
        self.now = 1000.0

    def __call__(self) -> float:
        """Return the time."""
        return self.now


def _buffer() -> Any:
    return SimpleNamespace(is_valid=lambda: True)


def _item(item_id: str, details: Any = None, sources: tuple[str, ...] = ()) -> Any:
    mappings = [SimpleNamespace(item_id=s, provider_instance="yt", available=True) for s in sources]
    return SimpleNamespace(
        queue_item_id=item_id,
        name=item_id.upper(),
        media_type=MediaType.TRACK,
        duration=200,
        streamdetails=details,
        media_item=SimpleNamespace(provider_mappings=mappings),
    )


def _details(item_id: str, buffer: Any = None) -> Any:
    return SimpleNamespace(item_id=item_id, provider="yt", buffer=buffer)


class Setup:
    """A queue of items a (heard), b and c, with the stream at ``streamed``, and look-ahead."""

    def __init__(
        self,
        *,
        b_details: Any = None,
        analyzed: set[str] | None = None,
        streamed: int = 0,
        mode: CrossfadeMode = CrossfadeMode.SMART_CROSSFADE,
        mixes_item_boundaries: bool | None = None,
    ) -> None:
        """Build the queue, Music Assistant around it and look-ahead."""
        self.items = [
            _item("a", _details("yt-a", _buffer())),
            _item("b", b_details, sources=("yt-b",)),
            _item("c", None, sources=("yt-c",)),
        ]
        if streamed == 1:
            self.items[1].streamdetails = _details("yt-b", _buffer())
        self.queue = SimpleNamespace(
            queue_id="q",
            display_name="Downstairs",
            state=PlaybackState.PLAYING,
            current_item=self.items[0],
            current_index=0,
            index_in_buffer=streamed,
        )
        self.prepared: list[str] = []
        analyzed = analyzed or set()

        async def version(item_id: str, _provider: str, _domain: str) -> int | None:
            return ANALYSIS_VERSION if item_id in analyzed else None

        mass = MagicMock()
        mass.player_queues.get_item = lambda _q, index: self.items[index]
        mass.player_queues.get_next_item = self._next
        mass.player_queues.get_playback_protocol = lambda _q: (
            None
            if mixes_item_boundaries is None
            else SimpleNamespace(mixes_item_boundaries=mixes_item_boundaries)
        )
        mass.player_queues.prepare_next_audio_buffer = lambda _q, item_id: self.prepared.append(
            item_id
        )
        mass.streams.get_crossfade_mode = lambda _queue: mode
        mass.streams.audio_analysis.get_audio_analysis_version = version
        provider = SimpleNamespace(
            mass=mass, logger=MagicMock(), domain="smart_fades", analysis_version=ANALYSIS_VERSION
        )
        self.clock = Clock()
        self.look_ahead = LookAhead(provider, clock=self.clock)  # type: ignore[arg-type]

    def _next(self, _queue_id: str, item_id: str) -> Any:
        index = [item.queue_item_id for item in self.items].index(item_id) + 1
        return self.items[index] if index < len(self.items) else None

    async def poll_past_start(self) -> None:
        """Poll once as the stream starts its item, and again 20 seconds later."""
        await self.look_ahead.check_queue(self.queue)
        self.clock.now += 20
        await self.look_ahead.check_queue(self.queue)


async def test_waits_15_seconds_into_the_streamed_track() -> None:
    """Nothing is prepared while the streamed track's own download and analysis go first."""
    setup = Setup()
    await setup.look_ahead.check_queue(setup.queue)
    setup.clock.now += 5
    await setup.look_ahead.check_queue(setup.queue)
    assert setup.prepared == []


async def test_prepares_the_next_track_once_without_its_stream_details() -> None:
    """An unanalyzed next track is prepared once, without waiting for its stream details."""
    setup = Setup()
    await setup.poll_past_start()
    await setup.look_ahead.check_queue(setup.queue)
    assert setup.prepared == ["a"]


async def test_follows_the_stream_not_what_is_heard() -> None:
    """With a heard and b streamed, c is prepared."""
    setup = Setup(streamed=1)
    await setup.poll_past_start()
    assert setup.prepared == ["b"]


async def test_waits_for_the_streamed_tracks_own_buffer() -> None:
    """Preparing would replace the streamed track's own preparation, so it waits for that."""
    setup = Setup()
    setup.items[0].streamdetails.buffer = None
    await setup.poll_past_start()
    assert setup.prepared == []


async def test_skips_a_track_analyzed_from_any_source() -> None:
    """Before stream details load, an analysis of any of the track's sources counts."""
    setup = Setup(analyzed={"yt-b"})
    await setup.poll_past_start()
    assert setup.prepared == []


async def test_stream_details_decide_once_loaded() -> None:
    """Once loaded, the stream details' source decides, not the other sources."""
    setup = Setup(b_details=_details("yt-b2"), analyzed={"yt-b"})
    await setup.poll_past_start()
    assert setup.prepared == ["a"]


async def test_keeps_a_prepared_buffer_alive() -> None:
    """A prepared buffer is checked on every poll, which keeps it, and not prepared again."""
    checks: list[int] = []
    buffer = SimpleNamespace(is_valid=lambda: checks.append(1) or True)
    setup = Setup(b_details=_details("yt-b", buffer))
    await setup.poll_past_start()
    await setup.look_ahead.check_queue(setup.queue)
    assert setup.prepared == []
    assert len(checks) == 2


async def test_nothing_without_a_smart_fade() -> None:
    """A queue that won't smart-fade, by mode or by player, gets nothing prepared."""
    for setup in (
        Setup(mode=CrossfadeMode.STANDARD_CROSSFADE),
        Setup(mixes_item_boundaries=False),
    ):
        await setup.poll_past_start()
        assert setup.prepared == []
