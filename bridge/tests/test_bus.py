"""In-process event bus tests (ADR-0026, DEV-00).

Cover fan-out to independent sinks, the bounded drop-oldest overflow policy,
per-sink drop counting, and subscription lifecycle.
"""

from __future__ import annotations

import asyncio

import pytest

from biscuit_bridge.platform import ids
from biscuit_bridge.platform.bus import DEFAULT_MAXSIZE, EventBus
from biscuit_bridge.platform.envelope import Envelope


def _event(seq: int = 0) -> Envelope:
    return Envelope(
        event_id=ids.new_ulid(),
        type="status",
        ts="2026-01-01T00:00:00.000Z",
        device_id=ids.new_device_id(),
        adapter="marauder",
        transport="serial",
        payload={"seq": seq},
    )


def test_rejects_zero_maxsize() -> None:
    with pytest.raises(ValueError, match="maxsize"):
        EventBus(maxsize=0)


def test_default_maxsize() -> None:
    assert DEFAULT_MAXSIZE >= 1


def test_fan_out_to_every_sink() -> None:
    bus = EventBus()
    a = bus.subscribe("mqtt")
    b = bus.subscribe("live")
    assert set(bus.sinks) == {"mqtt", "live"}

    event = _event()
    bus.publish(event)

    async def drain() -> None:
        assert await a.get() is event
        assert await b.get() is event

    asyncio.run(drain())


def test_order_is_preserved_per_sink() -> None:
    bus = EventBus()
    sink = bus.subscribe("live")
    events = [_event(i) for i in range(5)]
    for event in events:
        bus.publish(event)

    async def drain() -> list[int]:
        return [(await sink.get()).payload["seq"] for _ in events]

    assert asyncio.run(drain()) == [0, 1, 2, 3, 4]


def test_overflow_drops_oldest_and_counts() -> None:
    bus = EventBus()
    sink = bus.subscribe("slow", maxsize=2)
    for i in range(5):  # 3 more than the queue can hold
        bus.publish(_event(i))

    assert sink.dropped == 3
    assert bus.drops() == {"slow": 3}

    async def drain() -> list[int]:
        return [sink.queue.get_nowait().payload["seq"] for _ in range(sink.queue.qsize())]

    # The two most recent survive; the three oldest were dropped.
    assert asyncio.run(drain()) == [3, 4]


def test_one_slow_sink_does_not_starve_a_fast_one() -> None:
    bus = EventBus()
    slow = bus.subscribe("slow", maxsize=1)
    fast = bus.subscribe("fast", maxsize=100)
    for i in range(10):
        bus.publish(_event(i))

    assert slow.dropped == 9
    assert fast.dropped == 0
    assert fast.queue.qsize() == 10


def test_drops_reports_every_sink() -> None:
    bus = EventBus()
    bus.subscribe("a", maxsize=1)
    bus.subscribe("b", maxsize=1)
    bus.publish(_event())
    bus.publish(_event())
    assert bus.drops() == {"a": 1, "b": 1}


def test_unsubscribe_stops_delivery() -> None:
    bus = EventBus()
    sink = bus.subscribe("gone")
    bus.unsubscribe("gone")
    assert bus.sinks == ()
    bus.publish(_event())
    assert sink.queue.qsize() == 0  # the detached queue received nothing


def test_unsubscribe_unknown_is_a_noop() -> None:
    bus = EventBus()
    bus.unsubscribe("never-there")  # no raise


def test_resubscribe_replaces_the_queue() -> None:
    bus = EventBus()
    first = bus.subscribe("live", maxsize=5)
    second = bus.subscribe("live", maxsize=5)
    assert first is not second
    bus.publish(_event())
    assert first.queue.qsize() == 0
    assert second.queue.qsize() == 1


def test_publish_with_no_sinks_is_safe() -> None:
    EventBus().publish(_event())  # no raise, nothing to deliver to
