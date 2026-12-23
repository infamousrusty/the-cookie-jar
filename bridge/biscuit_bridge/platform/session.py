"""Session supervision: per-device budgets, health and the read loop (ADR-0026).

A :class:`Session` is one managed device's task tree. It reads framed lines
from a :class:`~biscuit_bridge.transports.base.Transport`, applies two budgets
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
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from ..transports.base import Transport
from .adapter import Adapter, DecodeContext
from .bus import EventBus

log = logging.getLogger("biscuit_bridge.platform.session")

LINE_BUDGET_PER_S = 200
DECODE_WINDOW_S = 60.0
DECODE_DEGRADED_PER_WINDOW = 20
DECODE_LOST_PER_WINDOW = 100
LOST_BACKOFF_S = 30.0
WRITE_TIMEOUT_S = 5.0

MonoClock = Callable[[], float]
WallClock = Callable[[], datetime]


class SessionHealth(StrEnum):
    """Decode health of a session, independent of link health."""

    OK = "ok"
    DEGRADED = "degraded"
    LOST = "lost"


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
        "_bucket",
        "_bus",
        "_cmd_lock",
        "_firmware",
        "_health",
        "_mono",
        "_wall",
        "_write_timeout",
        "device_id",
        "stats",
        "transport",
    )

    def __init__(
        self,
        *,
        device_id: str,
        adapter: Adapter,
        transport: Transport,
        bus: EventBus,
        firmware: str | None = None,
        line_rate: float = LINE_BUDGET_PER_S,
        write_timeout: float = WRITE_TIMEOUT_S,
        mono_clock: MonoClock = time.monotonic,
        wall_clock: WallClock = lambda: datetime.now(UTC),
    ) -> None:
        self.device_id = device_id
        self.transport = transport
        self._adapter = adapter
        self._bus = bus
        self._firmware = firmware
        self._mono = mono_clock
        self._wall = wall_clock
        self._bucket = TokenBucket(line_rate, now=mono_clock())
        self._health = HealthBudget()
        self._write_timeout = write_timeout
        self._cmd_lock = asyncio.Lock()
        self.stats = SessionStats()

    @property
    def health(self) -> SessionHealth:
        return self._health.health(self._mono())

    async def run(self) -> None:
        """Read, budget, decode and publish until the transport's stream ends."""
        await self.transport.open()
        try:
            async for line in self.transport.lines():
                self.stats.lines_seen += 1
                now = self._mono()
                if not self._bucket.take(now):
                    self.stats.lines_dropped += 1
                    continue
                self._decode_and_publish(line, now)
        finally:
            await self.transport.close()

    def _decode_and_publish(self, line: str, now: float) -> None:
        ctx = DecodeContext(
            rx_ts=_iso_ms(self._wall()),
            device_id=self.device_id,
            adapter=self._adapter.name,
            transport=self.transport.name,
            firmware=self._firmware,
        )
        try:
            events = self._adapter.decode(line, ctx)
        except Exception:
            # Contain the fault per line; never log the line's content.
            self.stats.decode_errors += 1
            self._health.record_error(now)
            log.debug("decode error on %s (%s)", self.device_id, self._adapter.name)
            return
        for event in events:
            self._bus.publish(event)
            self.stats.events_published += 1

    async def send(self, capability: str, args: Mapping[str, str]) -> None:
        """Encode and write one command, serialised to one in flight."""
        async with self._cmd_lock:
            data = self._adapter.encode(capability, args)
            await self.transport.write_line(data, self._write_timeout)
