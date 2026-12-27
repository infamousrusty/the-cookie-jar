"""Session supervision tests (ADR-0026, DEV-00).

Cover the line-rate token bucket, the decode-error health budget with its
back-off, and the Session read loop (publishing, per-line fault containment,
drop counting, and one-in-flight command serialisation) against fakes.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import suppress

import pytest

from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext, FirmwareInfo, Step
from biscuit_bridge.platform.bus import EventBus
from biscuit_bridge.platform.envelope import Envelope
from biscuit_bridge.platform.errors import CommandError
from biscuit_bridge.platform.session import (
    ASK_AGAIN_S,
    DECODE_LOST_PER_WINDOW,
    IDENTIFY_TIMEOUT_S,
    HealthBudget,
    Phase,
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

    def identify_request(self) -> bytes | None:
        return None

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
        **{"mono_clock": lambda: 0.0, **kw},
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


# -- which firmware, stopping, and commands in steps -------------------------


class KnowingAdapter(FakeAdapter):
    """Asks, probes, stops and has steps."""

    def __init__(self) -> None:
        super().__init__()
        self.broken = False
        self.steps: list[Step] = []
        self.resets = 0

    def identify_request(self) -> bytes | None:
        return b"who"

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        if self.broken:
            raise ValueError("boom")
        return FirmwareInfo("fakefw", "Fake", "1.0") if "me" in lines else None

    def probe_request(self) -> bytes | None:
        return b"what"

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        return frozenset({"ble.scan"}) if "this" in probe else frozenset()

    def encode_stop(self) -> bytes:
        return b"stop"

    def due(self, now: float, ctx: DecodeContext) -> Step:
        return self.steps.pop(0) if self.steps else Step()

    def reset(self) -> None:
        self.resets += 1


class LiveTransport(FakeTransport):
    """Lines when the test says so."""

    def __init__(self) -> None:
        super().__init__([])
        self.said: asyncio.Queue[str] = asyncio.Queue()
        self.links = 1
        self.away = False

    async def write_line(self, data: bytes, timeout: float) -> None:
        if self.away:
            raise ConnectionError
        await super().write_line(data, timeout)

    async def lines(self) -> AsyncIterator[str]:
        while True:
            yield await self.said.get()

    def health(self) -> TransportHealth:
        return TransportHealth(open=True, links=self.links)

    @property
    def sent(self) -> list[bytes]:
        return [data for data, _ in self.writes]


def _live(check, adapter: FakeAdapter | None = None, **kw) -> None:
    async def main() -> None:
        transport = LiveTransport()
        bus = EventBus()
        sink = bus.subscribe("test", maxsize=1000)
        session = _session(transport, adapter or KnowingAdapter(), bus, tick=0.001, **kw)
        running = asyncio.create_task(session.run())
        try:
            await asyncio.wait_for(check(session, transport, sink.queue), 10)
        finally:
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running
        assert transport.closed == 1

    asyncio.run(main())


async def _until(seen) -> None:
    while not seen():
        await asyncio.sleep(0.001)


async def _to_ready(session: Session, transport: LiveTransport) -> None:
    await _until(lambda: transport.sent[-1:] == [b"who"])
    transport.said.put_nowait("me")
    await _until(lambda: transport.sent[-1:] == [b"what"])
    transport.said.put_nowait("this")
    await _until(lambda: session.phase is Phase.READY)


def test_a_device_is_asked_probed_and_stopped_before_it_is_ready() -> None:
    async def check(session, transport, events) -> None:
        with pytest.raises(CommandError) as refused:
            await session.send("ble.scan", {})
        assert refused.value.code == "device_not_ready"
        await _to_ready(session, transport)
        assert transport.sent == [b"who", b"what", b"stop"]
        # Nothing of what it said until then is an observation.
        assert events.qsize() == 1
        assert events.get_nowait().payload == {
            "session": "ready",
            "firmware": "Fake",
            "version": "1.0",
            "board": None,
            "capabilities": ["ble.scan"],
        }
        await session.send("ble.scan", {})
        with pytest.raises(CommandError) as refused:
            await session.send("wifi.scan.ap", {})
        assert refused.value.code == "not_offered"

    _live(check)


def test_a_fault_while_the_firmware_is_read_is_contained() -> None:
    adapter = KnowingAdapter()

    async def check(session, transport, events) -> None:
        adapter.broken = True
        transport.said.put_nowait("me")
        await _until(lambda: session.stats.decode_errors == 1)
        adapter.broken = False
        await _to_ready(session, transport)

    _live(check, adapter)


def test_a_new_link_starts_from_the_beginning() -> None:
    adapter = KnowingAdapter()

    async def check(session, transport, events) -> None:
        await _to_ready(session, transport)
        transport.links += 1
        await _until(lambda: session.phase is Phase.ASKING)
        assert adapter.resets == 1
        assert (session.info, session.offered) == (None, frozenset())
        await _to_ready(session, transport)

    _live(check, adapter)


def test_steps_are_written_and_published() -> None:
    adapter = KnowingAdapter()

    async def check(session, transport, events) -> None:
        await _to_ready(session, transport)
        (event,) = FakeAdapter().decode("late", session._context())
        adapter.steps.append(Step(writes=[b"one", b"two"], events=[event]))
        await _until(lambda: transport.sent[-2:] == [b"one", b"two"])
        assert events.get_nowait().payload["session"] == "ready"
        assert events.get_nowait().payload == {"line": "late"}

    _live(check, adapter)


def test_a_write_that_fails_does_not_end_the_session() -> None:
    adapter = KnowingAdapter()

    async def check(session, transport, events) -> None:
        await _to_ready(session, transport)
        transport.away = True
        adapter.steps.append(Step(writes=[b"lost"]))
        await _until(lambda: not adapter.steps)
        transport.away = False
        adapter.steps.append(Step(writes=[b"again"]))
        await _until(lambda: transport.sent[-1] == b"again")

    _live(check, adapter)


def test_a_step_never_follows_a_stop_that_came_first() -> None:
    """It would start again what was just stopped."""

    class Hopping(KnowingAdapter):
        running = True

        def encode_stop(self) -> bytes:
            self.running = False
            return b"stop"

        def due(self, now: float, ctx: DecodeContext) -> Step:
            return Step(writes=[b"sleep", b"receive"]) if self.running else Step()

    adapter = Hopping()

    async def check(session, transport, events) -> None:
        await _to_ready(session, transport)
        for _ in range(50):
            adapter.running = True
            await asyncio.sleep(0.002)
            await session.stop()
            await asyncio.sleep(0.002)
            assert transport.sent[-1] == b"stop"

    _live(check, adapter)


def test_a_lost_session_reads_and_sends_nothing_but_a_stop() -> None:
    adapter = KnowingAdapter()

    async def check(session, transport, events) -> None:
        await _to_ready(session, transport)
        for _ in range(DECODE_LOST_PER_WINDOW):
            session._health.record_error(0.0)
        dropped = session.stats.lines_dropped
        transport.said.put_nowait("line")
        await _until(lambda: session.stats.lines_dropped == dropped + 1)
        with pytest.raises(CommandError) as refused:
            await session.send("ble.scan", {})
        assert refused.value.code == "device_not_ready"
        await session.stop()
        assert transport.sent[-1] == b"stop"

    _live(check, adapter)


def test_a_firmware_without_a_stop_says_so() -> None:
    session = _session(FakeTransport([]), FakeAdapter(), EventBus())
    with pytest.raises(CommandError) as refused:
        asyncio.run(session.stop())
    assert refused.value.code == "not_offered"


# -- binary frames -----------------------------------------------------------


class RadioAdapter:
    """Frames in, frames out: two bytes of identity, then readings."""

    name = "radio"

    def identify_request(self) -> bytes | None:
        return b"\x01"

    def parse_identity(self, received: Sequence[bytes]) -> FirmwareInfo | None:
        return FirmwareInfo("radio", "Radio", "2") if b"\x81\x02" in received else None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        return frozenset({"ble.scan"})

    def probe_request(self) -> bytes | None:
        return None

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[bytes]) -> frozenset[str]:
        return self.declared_capabilities(fw)

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        return b"\x02\n\x00"

    def decode(self, received: bytes, ctx: DecodeContext) -> Sequence[Envelope]:
        return FakeAdapter().decode(received.hex(), ctx)


class RadioTransport:
    name = "serial"

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.said: asyncio.Queue[bytes] = asyncio.Queue()

    async def open(self) -> None: ...

    async def close(self) -> None: ...

    async def write_frame(self, data: bytes, timeout: float) -> None:
        self.sent.append(data)

    async def frames(self) -> AsyncIterator[bytes]:
        while True:
            yield await self.said.get()

    def health(self) -> TransportHealth:
        return TransportHealth(open=True, links=1)


def test_a_radio_that_speaks_in_frames_has_the_same_session() -> None:
    async def main() -> None:
        transport = RadioTransport()
        bus = EventBus()
        events = bus.subscribe("test", maxsize=10).queue
        session = _session(transport, RadioAdapter(), bus, tick=0.001)
        running = asyncio.create_task(session.run())
        await _until(lambda: transport.sent == [b"\x01"])
        transport.said.put_nowait(b"\x81\x02")
        await _until(lambda: session.phase is Phase.READY)
        await session.send("ble.scan", {})
        # Bytes that would end a line are nothing special here.
        assert transport.sent == [b"\x01", b"\x02\n\x00"]
        transport.said.put_nowait(b"\x0a\xff")
        await _until(lambda: events.qsize() == 2)
        assert events.get_nowait().payload["firmware"] == "Radio"
        assert events.get_nowait().payload == {"line": "0aff"}
        running.cancel()
        with suppress(asyncio.CancelledError):
            await running

    asyncio.run(asyncio.wait_for(main(), 10))


def test_what_a_radio_hands_over_before_it_is_ready_is_kept() -> None:
    class Slow(RadioAdapter):
        """Is asked what it can do, and pushes a message before it answers."""

        def probe_request(self) -> bytes | None:
            return b"\x03"

        def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[bytes]) -> frozenset[str]:
            return self.declared_capabilities(fw) if b"\x83" in probe else frozenset()

    async def main() -> None:
        transport = RadioTransport()
        bus = EventBus()
        events = bus.subscribe("test", maxsize=10).queue
        session = _session(transport, Slow(), bus, tick=0.001)
        running = asyncio.create_task(session.run())
        await _until(lambda: transport.sent == [b"\x01"])
        for frame in (b"\xee", b"\x81\x02", b"\x10", b"\x83", b"\x11"):
            transport.said.put_nowait(frame)
        await _until(lambda: events.qsize() == 4)
        assert events.get_nowait().payload["session"] == "ready"
        # In order, after "ready", and without what came before it said who it is.
        assert [events.get_nowait().payload["line"] for _ in range(3)] == ["10", "83", "11"]
        running.cancel()
        with suppress(asyncio.CancelledError):
            await running

    asyncio.run(asyncio.wait_for(main(), 10))


@pytest.mark.parametrize("speaks", [False, True])
def test_only_a_silent_device_is_asked_again(speaks) -> None:
    clock = [0.0]

    async def asked_three_times(session, transport, already: int) -> None:
        for asked in range(already + 1, already + 4):
            await _until(lambda asked=asked: len(transport.sent) == asked)
            if speaks and asked == 1:
                transport.said.put_nowait("another firmware")
                await _until(lambda: session.stats.lines_seen == 1)
            clock[0] += IDENTIFY_TIMEOUT_S
        await _until(lambda: session.phase is Phase.UNKNOWN_DEVICE)

    async def check(session, transport, events) -> None:
        await asked_three_times(session, transport, 0)
        clock[0] += ASK_AGAIN_S
        if speaks:
            # It is something else, and is left alone.
            await asyncio.sleep(0.05)
            assert session.phase is Phase.UNKNOWN_DEVICE
        else:
            await asked_three_times(session, transport, 3)
            clock[0] += ASK_AGAIN_S
            await _until(lambda: len(transport.sent) == 7)
            transport.said.put_nowait("me")
            await _until(lambda: session.phase is Phase.PROBING)
        assert set(transport.sent) == {b"who"}
        # Said once, however often it was asked.
        assert events.get_nowait().payload == {"session": "unknown_device"}
        assert events.empty()

    _live(check, mono_clock=lambda: clock[0])
