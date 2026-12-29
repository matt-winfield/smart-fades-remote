"""
Tests for look-ahead's decisions, against stand-ins for Music Assistant's queues.

Run inside the Music Assistant image with this repo's smart_fades folder installed:
  docker run --rm -v "$PWD:/repo" \
    -v "$PWD/smart_fades:/app/venv/lib/python3.14/site-packages/music_assistant/providers/smart_fades:ro" \
    --entrypoint /app/venv/bin/python ghcr.io/music-assistant/server:2.11.1 /repo/tests/test_lookahead.py
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

from music_assistant_models.enums import MediaType, PlaybackState

from music_assistant.providers.smart_fades.lookahead import LookAhead

VERSION = 3


class FakeMass:
    """Just enough of Music Assistant for look-ahead to decide."""

    def __init__(
        self, queue: Any, items: list[Any], analysed: set[tuple[str, str]], protocol: Any
    ) -> None:
        self.prepared: list[tuple[str, str]] = []
        self._items = items
        self._analysed = analysed
        self._protocol = protocol
        self.mode = "smart_crossfade"
        self.player_queues = SimpleNamespace(
            all=lambda: [queue],
            get_item=lambda queue_id, index: self._items[index] if index < len(self._items) else None,
            get_next_item=self._next,
            get_playback_protocol=lambda queue_id: self._protocol,
            prepare_next_audio_buffer=lambda queue_id, item_id: self.prepared.append((queue_id, item_id)),
        )
        self.streams = SimpleNamespace(
            get_crossfade_mode=lambda q: SimpleNamespace(value=self.mode),
            audio_analysis=SimpleNamespace(get_audio_analysis_version=self._version),
        )

    def _next(self, queue_id: str, item_id: str) -> Any:
        ids = [i.queue_item_id for i in self._items]
        index = ids.index(item_id) + 1
        return self._items[index] if index < len(self._items) else None

    async def _version(self, item_id: str, provider: str, domain: str) -> int | None:
        return VERSION if (item_id, provider) in self._analysed else None


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def ready_buffer() -> Any:
    return SimpleNamespace(is_valid=lambda: True)


def make(
    *,
    details: Any = None,
    mappings: tuple[tuple[str, str], ...] = (("yt-b", "ytmusic--x"),),
    analysed: set[tuple[str, str]] | None = None,
    protocol: Any = None,
    in_buffer: int | None = None,
) -> tuple[LookAhead, FakeMass, Any, Clock]:
    """Queue of A (heard), B, C; the stream produces item ``in_buffer`` (default A)."""

    def item(item_id: str, name: str, item_details: Any, item_mappings: tuple[tuple[str, str], ...]) -> Any:
        return SimpleNamespace(
            queue_item_id=item_id, name=name, media_type=MediaType.TRACK, duration=200,
            streamdetails=item_details,
            media_item=SimpleNamespace(provider_mappings=[
                SimpleNamespace(item_id=i, provider_instance=p, available=True) for i, p in item_mappings
            ]),
        )  # fmt: skip

    streaming = SimpleNamespace(item_id="yt-x", provider="ytmusic--x", media_type=MediaType.TRACK, buffer=ready_buffer())
    a = item("a", "A", streaming, ())
    b = item("b", "B", details, mappings)
    c = item("c", "C", None, (("yt-c", "ytmusic--x"),))
    if in_buffer == 1:
        b.streamdetails = streaming
    queue = SimpleNamespace(
        queue_id="q", display_name="Downstairs", state=PlaybackState.PLAYING, current_item=a,
        current_index=0, index_in_buffer=in_buffer, elapsed_time=0,
    )  # fmt: skip
    mass = FakeMass(queue, [a, b, c], analysed or set(), protocol)
    clock = Clock()
    look_ahead = LookAhead(
        mass, lambda: logging.getLogger("test"), "smart_fades", VERSION, lambda: True, clock=clock  # type: ignore[arg-type]
    )
    return look_ahead, mass, queue, clock


async def poll_past_start(look_ahead: LookAhead, queue: Any, clock: Clock) -> None:
    """One poll that sees the streamed track start, one 20 s later."""
    await look_ahead._check_queue(queue)
    clock.now += 20
    await look_ahead._check_queue(queue)


async def main() -> None:
    # not yet 15 s since the stream started the track -> wait
    look_ahead, mass, queue, clock = make()
    await look_ahead._check_queue(queue)
    clock.now += 5
    await look_ahead._check_queue(queue)
    assert mass.prepared == [], mass.prepared

    # the fix: no stream details yet, not analysed -> prepared, and only once
    look_ahead, mass, queue, clock = make()
    await poll_past_start(look_ahead, queue, clock)
    await look_ahead._check_queue(queue)
    assert mass.prepared == [("q", "a")], mass.prepared

    # the stream runs a track ahead of what is heard (A heard, B streamed) -> C is prepared
    look_ahead, mass, queue, clock = make(in_buffer=1)
    await poll_past_start(look_ahead, queue, clock)
    assert mass.prepared == [("q", "b")], mass.prepared

    # the streamed track's own buffer is not ready yet -> leave Music Assistant's preparation be
    look_ahead, mass, queue, clock = make()
    queue.current_item.streamdetails.buffer = None
    await poll_past_start(look_ahead, queue, clock)
    assert mass.prepared == [], mass.prepared

    # no stream details, but one of the track's sources is analysed -> nothing to do
    look_ahead, mass, queue, clock = make(analysed={("yt-b", "ytmusic--x")})
    await poll_past_start(look_ahead, queue, clock)
    assert mass.prepared == [], mass.prepared

    # stream details loaded: their source decides, not the mappings
    details = SimpleNamespace(item_id="yt-b2", provider="ytmusic--x", media_type=MediaType.TRACK, buffer=None)
    look_ahead, mass, queue, clock = make(details=details, analysed={("yt-b", "ytmusic--x")})
    await poll_past_start(look_ahead, queue, clock)
    assert mass.prepared == [("q", "a")], mass.prepared

    # a valid buffer is kept alive (is_valid called on each poll) and not prepared again
    checks: list[int] = []
    buffer = SimpleNamespace(is_valid=lambda: checks.append(1) or True)
    details = SimpleNamespace(item_id="yt-b", provider="ytmusic--x", media_type=MediaType.TRACK, buffer=buffer)
    look_ahead, mass, queue, clock = make(details=details)
    await poll_past_start(look_ahead, queue, clock)
    await look_ahead._check_queue(queue)
    assert mass.prepared == [] and len(checks) == 2, (mass.prepared, checks)

    # a player that plays track by track never fades -> nothing to prepare for
    look_ahead, mass, queue, clock = make(protocol=SimpleNamespace(mixes_item_boundaries=False))
    await poll_past_start(look_ahead, queue, clock)
    assert mass.prepared == []

    # crossfade not smart -> nothing
    look_ahead, mass, queue, clock = make()
    mass.mode = "standard_crossfade"
    await poll_past_start(look_ahead, queue, clock)
    assert mass.prepared == []

    print("look-ahead tests passed")


if __name__ == "__main__":
    asyncio.run(main())
