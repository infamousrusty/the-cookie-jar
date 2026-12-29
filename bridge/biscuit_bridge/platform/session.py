"""Session supervision: per-device budgets, health and the read loop (ADR-0026).

A :class:`Session` is one managed device's task tree. It reads framed lines
(or binary frames) from a :class:`~biscuit_bridge.transports.base.Transport`, applies two budgets
so one faulty or flooding stream cannot degrade the host or the other sessions,
decodes each line with a pure :class:`~biscuit_bridge.platform.adapter.Adapter`
with per-line exception containment, and publishes the resulting envelopes to
the in-process :class:`~biscuit_bridge.platform.bus.EventBus`. Outbound commands
are serialised to one in flight.

Budgets (ADR-0026 / programme ADR-P04):

* **Line rate** — a token bucket, default 200 lines/s; excess lines are dropped
  and counted rather than queued.
* **Decode errors** — a 60-second sliding window: at or above 20 errors the
  session is ``degraded``; at or above 100 it is ``lost`` and backs off.

Before a device is offered for anything, the session finds out which firmware
answers (ADR-0070). Where the adapter knows how to ask, it asks, reads nothing else
from the lines until it has the answer, and refuses commands. Then it asks what this
version can do, and ends a scan that an earlier session may have left running. The
same again when the device was unplugged or restarted in between.

This supervisor serves the managed serial firmwares added from PR-05 on. The
existing Biscuit BLE path in ``runner.py`` is unchanged by this slice; its
migration to a ``ble/biscuit`` session (the split ADR-0026 calls for) lands with
the serial transport, so the split is proven against two real session types.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from ..transports.base import FrameTransport, Transport
from . import ids
from .adapter import (
    Adapter,
    DecodeContext,
    FirmwareInfo,
    FrameAdapter,
    SteppedAdapter,
    StoppableAdapter,
    Translator,
)
from .bus import EventBus
from .envelope import Envelope
from .errors import CommandError

log = logging.getLogger("biscuit_bridge.platform.session")

LINE_BUDGET_PER_S = 200
DECODE_WINDOW_S = 60.0
DECODE_DEGRADED_PER_WINDOW = 20
DECODE_LOST_PER_WINDOW = 100
LOST_BACKOFF_S = 30.0
WRITE_TIMEOUT_S = 5.0
# How often an adapter whose commands take several steps is asked for the next one.
TICK_S = 0.1
# A board that restarts when its port is opened needs a few seconds to answer.
IDENTIFY_TIMEOUT_S = 4.0
IDENTIFY_ATTEMPTS = 3
# One that said nothing at all may have no power yet, behind a link that stays open.
ASK_AGAIN_S = 60.0
# Of what a device says while it is asked who it is, the last so many lines are read.
IDENTITY_LINES = 40
# Frames that come after a radio said who it is and before it is ready.
EARLY_FRAMES = 256

MonoClock = Callable[[], float]
WallClock = Callable[[], datetime]


class SessionHealth(StrEnum):
    """Decode health of a session, independent of link health."""

    OK = "ok"
    DEGRADED = "degraded"
    LOST = "lost"


class Phase(StrEnum):
    """How far a session has come with finding out what it talks to."""

    ASKING = "asking"
    PROBING = "probing"
    SETTLING = "settling"
    READY = "ready"
    # Another firmware than the one chosen, or no answer at all.
    UNKNOWN_DEVICE = "unknown_device"
    # The right firmware, in a version that cannot do any of it.
    NOTHING_OFFERED = "nothing_offered"


class TokenBucket:
    """Monotonic-clock token bucket for a per-session rate budget.

    ``rate`` tokens accrue per second up to ``capacity`` (default = one second
    of rate). :meth:`take` returns whether a token was available and consumes
    one if so; it never blocks.
    """

    __slots__ = ("_capacity", "_last", "_rate", "_tokens")

    def __init__(
        self, rate: float = LINE_BUDGET_PER_S, capacity: float | None = None, *, now: float = 0.0
    ) -> None:
        if rate <= 0:
            raise ValueError("rate must be > 0")
        cap = rate if capacity is None else capacity
        if cap <= 0:
            raise ValueError("capacity must be > 0")
        self._rate = rate
        self._capacity = cap
        self._tokens = cap
        self._last = now

    def take(self, now: float, cost: float = 1.0) -> bool:
        elapsed = now - self._last
        if elapsed > 0:
            self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
            self._last = now
        if self._tokens >= cost:
            self._tokens -= cost
            return True
        return False


class HealthBudget:
    """Sliding-window decode-error budget with a lost-state back-off."""

    __slots__ = (
        "_backoff",
        "_backoff_until",
        "_degraded",
        "_errors",
        "_lost",
        "_window",
    )

    def __init__(
        self,
        *,
        window_s: float = DECODE_WINDOW_S,
        degraded_at: int = DECODE_DEGRADED_PER_WINDOW,
        lost_at: int = DECODE_LOST_PER_WINDOW,
        backoff_s: float = LOST_BACKOFF_S,
    ) -> None:
        if not 0 < degraded_at <= lost_at:
            raise ValueError("require 0 < degraded_at <= lost_at")
        self._window = window_s
        self._degraded = degraded_at
        self._lost = lost_at
        self._backoff = backoff_s
        self._errors: deque[float] = deque()
        self._backoff_until = 0.0

    def _evict(self, now: float) -> None:
        cutoff = now - self._window
        errors = self._errors
        while errors and errors[0] < cutoff:
            errors.popleft()

    def record_error(self, now: float) -> None:
        self._evict(now)
        self._errors.append(now)
        if len(self._errors) >= self._lost:
            self._backoff_until = now + self._backoff

    def health(self, now: float) -> SessionHealth:
        self._evict(now)
        if now < self._backoff_until:
            return SessionHealth.LOST
        count = len(self._errors)
        if count >= self._lost:
            return SessionHealth.LOST
        if count >= self._degraded:
            return SessionHealth.DEGRADED
        return SessionHealth.OK


@dataclass(slots=True)
class SessionStats:
    """Counters for the overview and diagnostics; no device data."""

    lines_seen: int = 0
    lines_dropped: int = 0
    decode_errors: int = 0
    events_published: int = 0


def _iso_ms(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Session:
    """Drive one device's transport and adapter under per-session budgets."""

    __slots__ = (
        "_adapter",
        "_asked_at",
        "_attempts",
        "_bucket",
        "_bus",
        "_cmd_lock",
        "_early",
        "_firmware",
        "_health",
        "_heard",
        "_links",
        "_mono",
        "_spoke",
        "_tick",
        "_told",
        "_wall",
        "_write_timeout",
        "device_id",
        "info",
        "offered",
        "phase",
        "stats",
        "transport",
    )

    def __init__(
        self,
        *,
        device_id: str,
        adapter: Adapter | FrameAdapter,
        transport: Transport | FrameTransport,
        bus: EventBus,
        firmware: str | None = None,
        line_rate: float = LINE_BUDGET_PER_S,
        write_timeout: float = WRITE_TIMEOUT_S,
        tick: float = TICK_S,
        mono_clock: MonoClock = time.monotonic,
        wall_clock: WallClock = lambda: datetime.now(UTC),
    ) -> None:
        self.device_id = device_id
        self.transport = transport
        # The two belong together: lines of text for the one, frames for the other.
        self._adapter: Translator[Any] = adapter
        self._bus = bus
        self._firmware = firmware
        self._mono = mono_clock
        self._wall = wall_clock
        self._tick = tick
        self._bucket = TokenBucket(line_rate, now=mono_clock())
        self._health = HealthBudget()
        self._write_timeout = write_timeout
        self._cmd_lock = asyncio.Lock()
        self.stats = SessionStats()
        self.info: FirmwareInfo | None = None
        self.offered: frozenset[str] = frozenset()
        self.phase = Phase.READY
        self._asked_at = 0.0
        self._attempts = 0
        self._heard: deque[str | bytes] = deque(maxlen=IDENTITY_LINES)
        self._early: deque[tuple[str | bytes, DecodeContext]] = deque(maxlen=EARLY_FRAMES)
        self._spoke = False
        self._told: Phase | None = None
        self._links = 0
        self._begin()

    @property
    def health(self) -> SessionHealth:
        return self._health.health(self._mono())

    @property
    def links(self) -> int:
        """Grows when the device was away: it has forgotten what it was told."""
        return self._links

    # -- running -------------------------------------------------------------

    async def run(self) -> None:
        """Read, budget, decode and publish until the transport's stream ends."""
        await self.transport.open()
        self._links = self.transport.health().links
        self._begin()
        pacing = asyncio.create_task(self._pace())
        try:
            async for line in self._received():
                self.stats.lines_seen += 1
                now = self._mono()
                if not self._bucket.take(now) or self._health.health(now) is SessionHealth.LOST:
                    self.stats.lines_dropped += 1
                    continue
                if self.phase is Phase.READY:
                    self._decode_and_publish(line, self._context())
                else:
                    self._listen(line, now)
        finally:
            pacing.cancel()
            with suppress(asyncio.CancelledError):
                await pacing
            await self.transport.close()

    def _received(self) -> AsyncIterator[str] | AsyncIterator[bytes]:
        if isinstance(self.transport, FrameTransport):
            return self.transport.frames()
        return self.transport.lines()

    async def _pace(self) -> None:
        """Whatever is due by the clock, not because a line came."""
        while True:
            try:
                await self._due()
            except Exception as exc:
                # A write fails while the device is away. The next turn tries again.
                log.debug("%s could not be written to (%s)", self.device_id, type(exc).__name__)
            await asyncio.sleep(self._tick)

    async def _due(self) -> None:
        links = self.transport.health().links
        if links != self._links:
            self._links = links
            if isinstance(self._adapter, SteppedAdapter):
                self._adapter.reset()
            self._begin()
            self._status("link_restored")
        if self.phase in (Phase.ASKING, Phase.PROBING):
            await self._ask()
        elif self.phase is Phase.SETTLING and self.info is not None:
            # A scan of an earlier session may still run. End it before anyone can
            # start one, or it would end theirs.
            if isinstance(self._adapter, StoppableAdapter):
                await self.stop()
            self.phase = Phase.READY
            self._told = None
            self._status(
                self.phase,
                firmware=self.info.firmware,
                version=self.info.version,
                board=self.info.board,
                capabilities=sorted(self.offered),
            )
            while self._early:
                self._decode_and_publish(*self._early.popleft())
        elif (
            self.phase is Phase.UNKNOWN_DEVICE
            and not self._spoke
            and self._mono() - self._asked_at >= ASK_AGAIN_S
        ):
            self._begin()
        elif self.phase is Phase.READY and isinstance(self._adapter, SteppedAdapter):
            # Asked with the lock held: a step that waited behind a stop would start
            # again what was just stopped.
            async with self._cmd_lock:
                step = self._adapter.due(self._mono(), self._context())
                self._publish(step.events)
                for data in step.writes:
                    await self._put(data)

    # -- which firmware is it ------------------------------------------------

    def _begin(self) -> None:
        self.info = None
        self.offered = frozenset()
        self._heard.clear()
        self._early.clear()
        self._spoke = False
        self._attempts = 0
        # An adapter that cannot ask is taken at its word.
        can_ask = self._adapter.identify_request() is not None
        self.phase = Phase.ASKING if can_ask else Phase.READY

    async def _ask(self) -> None:
        """Ask, and ask again when nothing recognisable came back."""
        now = self._mono()
        if self._attempts and now - self._asked_at < IDENTIFY_TIMEOUT_S:
            return
        if self._attempts == IDENTIFY_ATTEMPTS:
            # Nothing more is written to it.
            self.phase = (
                Phase.UNKNOWN_DEVICE if self.phase is Phase.ASKING else Phase.NOTHING_OFFERED
            )
            if self.phase is not self._told:
                self._told = self.phase
                self._status(self.phase)
            return
        request = (
            self._adapter.identify_request()
            if self.phase is Phase.ASKING
            else self._adapter.probe_request()
        )
        self._attempts += 1
        self._asked_at = now
        self._heard.clear()
        async with self._cmd_lock:
            await self._put(request or b"")

    def _listen(self, line: str | bytes, now: float) -> None:
        """What came before the device is ready: read for who it is and what it can do."""
        self._spoke = True
        self._heard.append(line)
        if self.info is not None and isinstance(self.transport, FrameTransport):
            # A radio hands over what it kept for us as soon as it has said who it is,
            # and only once. A board that prints lines says the same again.
            self._early.append((line, self._context()))
        try:
            if self.phase is Phase.ASKING:
                self.info = self._adapter.parse_identity(tuple(self._heard))
                if self.info is None:
                    return
                self._firmware = self.info.version or self.info.firmware
                self._heard.clear()
                self._attempts = 0
                self.phase = Phase.PROBING
                if self._adapter.probe_request() is not None:
                    return
            if self.phase is Phase.PROBING and self.info is not None:
                self.offered = self._adapter.verified_capabilities(self.info, tuple(self._heard))
        except Exception:
            self.stats.decode_errors += 1
            self._health.record_error(now)
            return
        if self.offered:
            self.phase = Phase.SETTLING

    # -- events --------------------------------------------------------------

    def _context(self) -> DecodeContext:
        return DecodeContext(
            rx_ts=_iso_ms(self._wall()),
            device_id=self.device_id,
            adapter=self._adapter.name,
            transport=self.transport.name,
            firmware=self._firmware,
        )

    def _status(self, state: str, **more: object) -> None:
        ctx = self._context()
        self._publish(
            [
                Envelope(
                    event_id=ids.new_ulid(),
                    type="status",
                    ts=ctx.rx_ts,
                    device_id=ctx.device_id,
                    adapter=ctx.adapter,
                    transport=ctx.transport,
                    payload={"session": str(state), **more},
                )
            ]
        )

    def _publish(self, events: Sequence[Envelope]) -> None:
        for event in events:
            self._bus.publish(event)
            self.stats.events_published += 1

    def _decode_and_publish(self, line: str | bytes, ctx: DecodeContext) -> None:
        try:
            events = self._adapter.decode(line, ctx)
        except Exception:
            # Contain the fault per line; never log the line's content.
            self.stats.decode_errors += 1
            self._health.record_error(self._mono())
            log.debug("decode error on %s (%s)", self.device_id, self._adapter.name)
            return
        self._publish(events)

    # -- commands ------------------------------------------------------------

    async def send(self, capability: str, args: Mapping[str, str]) -> None:
        """Encode and write one command, serialised to one in flight."""
        if self.phase is not Phase.READY or self.health is SessionHealth.LOST:
            raise CommandError("device_not_ready")
        if self.info is not None and capability not in self.offered:
            raise CommandError("not_offered", capability)
        async with self._cmd_lock:
            await self._put(self._adapter.encode(capability, args))

    async def stop(self) -> None:
        """End whatever runs. Also in a session that is lost: a stop is never refused."""
        if not isinstance(self._adapter, StoppableAdapter):
            raise CommandError("not_offered", "stop")
        async with self._cmd_lock:
            await self._put(self._adapter.encode_stop())

    async def _put(self, data: bytes) -> None:
        if not data:
            return
        if isinstance(self.transport, FrameTransport):
            await self.transport.write_frame(data, self._write_timeout)
        else:
            await self.transport.write_line(data, self._write_timeout)
