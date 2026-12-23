"""Session supervision tests (ADR-0026, DEV-00).

Cover the line-rate token bucket, the decode-error health budget with its
back-off, and the Session read loop (publishing, per-line fault containment,
drop counting, and one-in-flight command serialisation) against fakes.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence

import pytest

from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext
from biscuit_bridge.platform.bus import EventBus
from biscuit_bridge.platform.envelope import Envelope
from biscuit_bridge.platform.session import (
    HealthBudget,
    Session,
    SessionHealth,
    TokenBucket,
)
from biscuit_bridge.transports.base import TransportHealth

# -- TokenBucket -------------------------------------------------------------


def test_token_bucket_rejects_bad_params() -> None:
    with pytest.raises(ValueError, match="rate"):
        TokenBucket(0)
    with pytest.raises(ValueError, match="capacity"):
        TokenBucket(1, 0)


def test_token_bucket_spends_then_refills() -> None:
    bucket = TokenBucket(rate=10, capacity=2, now=0.0)
    assert bucket.take(0.0) is True
    assert bucket.take(0.0) is True
    assert bucket.take(0.0) is False  # capacity exhausted, no time passed
    # 0.1 s at 10/s refills exactly one token.
    assert bucket.take(0.1) is True
    assert bucket.take(0.1) is False


def test_token_bucket_caps_at_capacity() -> None:
    bucket = TokenBucket(rate=10, capacity=2, now=0.0)
    bucket.take(0.0)
    bucket.take(0.0)  # drained
    # A long idle must not accrue more than capacity.
    assert bucket.take(1000.0) is True
    assert bucket.take(1000.0) is True
    assert bucket.take(1000.0) is False


# -- HealthBudget ------------------------------------------------------------


def test_health_budget_rejects_bad_thresholds() -> None:
    with pytest.raises(ValueError):
        HealthBudget(degraded_at=0)
    with pytest.raises(ValueError):
        HealthBudget(degraded_at=10, lost_at=5)


def test_health_degrades_then_lost_then_recovers() -> None:
    hb = HealthBudget(window_s=60, degraded_at=3, lost_at=5, backoff_s=30)
    assert hb.health(0.0) is SessionHealth.OK
    for t in (1.0, 2.0):
        hb.record_error(t)
    assert hb.health(2.0) is SessionHealth.OK  # 2 < 3
    hb.record_error(3.0)
    assert hb.health(3.0) is SessionHealth.DEGRADED  # 3 >= 3
    for t in (4.0, 5.0):
        hb.record_error(t)
    assert hb.health(5.0) is SessionHealth.LOST  # 5 >= 5, back-off armed
    # Still lost during back-off even though errors have aged out.
    assert hb.health(34.0) is SessionHealth.LOST  # 34 < 5 + 30
    # Window is 60 s, so at 66 s all five errors have aged out and back-off
    # (to 35 s) has passed.
    assert hb.health(66.0) is SessionHealth.OK


def test_health_stays_lost_by_count_after_backoff_expires() -> None:
    # Short back-off: it expires while the errors are still inside the window,
    # so the lost state is held by the error count, not the back-off timer.
    hb = HealthBudget(window_s=60, degraded_at=3, lost_at=5, backoff_s=1)
    for t in range(5):
        hb.record_error(float(t))
    assert hb.health(10.0) is SessionHealth.LOST  # back-off (to 5 s) gone; 5 errors in window
    assert hb.health(66.0) is SessionHealth.OK  # all five errors aged out of the 60 s window


def test_health_window_slides() -> None:
    hb = HealthBudget(window_s=60, degraded_at=2, lost_at=100)
    hb.record_error(0.0)
    hb.record_error(1.0)
    assert hb.health(1.0) is SessionHealth.DEGRADED
    # Both errors are older than the window now.
    assert hb.health(62.0) is SessionHealth.OK


# -- fakes -------------------------------------------------------------------


class FakeTransport:
    name = "fake"

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines
        self.opened = 0
        self.closed = 0
        self.writes: list[tuple[bytes, float]] = []
        self._in_write = 0
        self.max_concurrent_writes = 0

    async def open(self) -> None:
        self.opened += 1

    async def close(self) -> None:
        self.closed += 1

    async def write_line(self, data: bytes, timeout: float) -> None:
        self._in_write += 1
        self.max_concurrent_writes = max(self.max_concurrent_writes, self._in_write)
        await asyncio.sleep(0)  # yield, so overlap would show
        self.writes.append((data, timeout))
        self._in_write -= 1

    async def lines(self) -> AsyncIterator[str]:
        for line in self._lines:
            yield line

    def health(self) -> TransportHealth:
        return TransportHealth(open=self.opened > self.closed)


class FakeAdapter:
    name = "fakefw"

    def __init__(self, *, raise_on: str | None = None) -> None:
        self._raise_on = raise_on
        self.contexts: list[DecodeContext] = []

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        return f"{capability} {dict(args)}".encode()

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        self.contexts.append(ctx)
        if self._raise_on is not None and line == self._raise_on:
            raise ValueError("boom")
        return [
            Envelope(
                event_id=ids.new_ulid(),
                type="observation",
                ts=ctx.rx_ts,
                device_id=ctx.device_id,
                adapter=ctx.adapter,
                transport=ctx.transport,
                payload={"line": line},
            )
        ]


def _session(transport: FakeTransport, adapter: FakeAdapter, bus: EventBus, **kw) -> Session:
    return Session(
        device_id=ids.new_device_id(),
        adapter=adapter,
        transport=transport,
        bus=bus,
        mono_clock=lambda: 0.0,
        **kw,
    )


# -- Session run loop --------------------------------------------------------


def test_run_publishes_every_decoded_event() -> None:
    transport = FakeTransport(["a", "b", "c"])
    adapter = FakeAdapter()
    bus = EventBus()
    sink = bus.subscribe("test")
    session = _session(transport, adapter, bus)

    asyncio.run(session.run())

    assert transport.opened == 1
    assert transport.closed == 1
    assert session.stats.lines_seen == 3
    assert session.stats.lines_dropped == 0
    assert session.stats.events_published == 3
    assert sink.queue.qsize() == 3
    # The decode context the session built carries the right identity + ts.
    ctx = adapter.contexts[0]
    assert ctx.adapter == "fakefw"
    assert ctx.transport == "fake"
    assert ctx.rx_ts.endswith("Z")


def test_run_contains_a_decode_fault_and_continues() -> None:
    transport = FakeTransport(["good1", "bad", "good2"])
    adapter = FakeAdapter(raise_on="bad")
    bus = EventBus()
    sink = bus.subscribe("test")
    session = _session(transport, adapter, bus)

    asyncio.run(session.run())

    assert session.stats.lines_seen == 3
    assert session.stats.decode_errors == 1
    assert session.stats.events_published == 2  # the two good lines
    assert sink.queue.qsize() == 2
    assert transport.closed == 1  # closed even though a line faulted


def test_line_budget_drops_excess_and_counts() -> None:
    # rate 1, constant clock: the first line passes, the rest are dropped.
    transport = FakeTransport([f"l{i}" for i in range(5)])
    adapter = FakeAdapter()
    bus = EventBus()
    sink = bus.subscribe("test")
    session = _session(transport, adapter, bus, line_rate=1.0)

    asyncio.run(session.run())

    assert session.stats.lines_seen == 5
    assert session.stats.lines_dropped == 4
    assert session.stats.events_published == 1
    assert sink.queue.qsize() == 1


def test_health_property_reflects_budget() -> None:
    transport = FakeTransport([])
    session = _session(transport, FakeAdapter(), EventBus())
    assert session.health is SessionHealth.OK


def test_send_encodes_and_writes() -> None:
    transport = FakeTransport([])
    adapter = FakeAdapter()
    session = _session(transport, adapter, EventBus(), write_timeout=2.5)

    asyncio.run(session.send("wifi.scan.all", {"channel": "6"}))

    assert len(transport.writes) == 1
    data, timeout = transport.writes[0]
    assert data == b"wifi.scan.all {'channel': '6'}"
    assert timeout == 2.5


def test_send_is_serialised_to_one_in_flight() -> None:
    transport = FakeTransport([])
    session = _session(transport, FakeAdapter(), EventBus())

    async def main() -> None:
        await asyncio.gather(
            session.send("a", {}),
            session.send("b", {}),
            session.send("c", {}),
        )

    asyncio.run(main())
    assert transport.max_concurrent_writes == 1
    assert len(transport.writes) == 3
