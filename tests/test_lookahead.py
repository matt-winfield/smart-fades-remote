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

    def __init__(self, queue: Any, next_item: Any, analysed: set[tuple[str, str]], protocol: Any) -> None:
        self.prepared: list[tuple[str, str]] = []
        self._next_item = next_item
        self._analysed = analysed
        self._protocol = protocol
        self.mode = "smart_crossfade"
        self.player_queues = SimpleNamespace(
            all=lambda: [queue],
            get_next_item=lambda queue_id, cur: self._next_item,
            get_playback_protocol=lambda queue_id: self._protocol,
            prepare_next_audio_buffer=lambda queue_id, item_id: self.prepared.append((queue_id, item_id)),
        )
        self.streams = SimpleNamespace(
            get_crossfade_mode=lambda q: SimpleNamespace(value=self.mode),
            audio_analysis=SimpleNamespace(get_audio_analysis_version=self._version),
        )

    async def _version(self, item_id: str, provider: str, domain: str) -> int | None:
        return VERSION if (item_id, provider) in self._analysed else None


def make(
    *,
    details: Any = None,
    mappings: tuple[tuple[str, str], ...] = (("yt-b", "ytmusic--x"),),
    analysed: set[tuple[str, str]] | None = None,
    elapsed: float = 30,
    protocol: Any = None,
) -> tuple[LookAhead, FakeMass, Any]:
    current = SimpleNamespace(queue_item_id="a", name="A")
    queue = SimpleNamespace(
        queue_id="q", display_name="Downstairs", state=PlaybackState.PLAYING,
        current_item=current, elapsed_time=elapsed,
    )  # fmt: skip
    next_item = SimpleNamespace(
        queue_item_id="b", name="B", media_type=MediaType.TRACK, duration=200, streamdetails=details,
        media_item=SimpleNamespace(
            provider_mappings=[SimpleNamespace(item_id=i, provider_instance=p, available=True) for i, p in mappings]
        ),
    )  # fmt: skip
    mass = FakeMass(queue, next_item, analysed or set(), protocol)
    look_ahead = LookAhead(mass, lambda: logging.getLogger("test"), "smart_fades", VERSION, lambda: True)  # type: ignore[arg-type]
    return look_ahead, mass, queue


async def main() -> None:
    # the fix: no stream details yet, not analysed -> prepared right away, and only once
    look_ahead, mass, queue = make()
    await look_ahead._check_queue(queue)
    await look_ahead._check_queue(queue)
    assert mass.prepared == [("q", "a")], mass.prepared

    # no stream details, but one of the track's sources is analysed -> nothing to do
    look_ahead, mass, queue = make(analysed={("yt-b", "ytmusic--x")})
    await look_ahead._check_queue(queue)
    assert mass.prepared == [], mass.prepared

    # stream details loaded: their source decides, not the mappings
    details = SimpleNamespace(item_id="yt-b2", provider="ytmusic--x", media_type=MediaType.TRACK, buffer=None)
    look_ahead, mass, queue = make(details=details, analysed={("yt-b", "ytmusic--x")})
    await look_ahead._check_queue(queue)
    assert mass.prepared == [("q", "a")], mass.prepared

    # a valid buffer is kept alive (is_valid called on each poll) and not prepared again
    checks: list[int] = []
    buffer = SimpleNamespace(is_valid=lambda: checks.append(1) or True)
    details = SimpleNamespace(item_id="yt-b", provider="ytmusic--x", media_type=MediaType.TRACK, buffer=buffer)
    look_ahead, mass, queue = make(details=details)
    await look_ahead._check_queue(queue)
    await look_ahead._check_queue(queue)
    assert mass.prepared == [] and len(checks) == 2, (mass.prepared, checks)

    # too early in the current track -> wait
    look_ahead, mass, queue = make(elapsed=5)
    await look_ahead._check_queue(queue)
    assert mass.prepared == []

    # a player that plays track by track never fades -> nothing to prepare for
    look_ahead, mass, queue = make(protocol=SimpleNamespace(mixes_item_boundaries=False))
    await look_ahead._check_queue(queue)
    assert mass.prepared == []

    # crossfade not smart -> nothing
    look_ahead, mass, queue = make()
    mass.mode = "standard_crossfade"
    await look_ahead._check_queue(queue)
    assert mass.prepared == []

    print("look-ahead tests passed")


if __name__ == "__main__":
    asyncio.run(main())
