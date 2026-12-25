"""Bounded, admin-gated capture session for the diagnostic line tap.

One capture window at a time per Biscuit connection. The session owns the
monotonic clock, the time limit and the retention timer, and delegates
storage and cursor paging to :class:`.capture_buffer.CaptureBuffer`.

Captured lines are the Biscuit's raw, unredacted output plus the commands sent
to it. They are personal data and are held in memory only. They are dropped
when the window is cleared, when the config entry unloads, and automatically a
few minutes after the window ends, so a forgotten capture cannot linger. The
add-on redacts every line through its own pipeline before an operator may
review or download it.

The caller (the add-on, through the Supervisor's Core proxy) may ask for a
shorter window or fewer lines; it can never obtain more than the integration's
ceilings here, whatever it sends. Admittance to these commands is an admin gate
in :mod:`.websocket`; this module enforces the resource bounds.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from .capture_buffer import CaptureBuffer

# Integration ceilings. Bytes is a fixed ceiling, not caller-tunable; seconds
# and lines are clamped down to these from whatever the caller requests.
MAX_SECONDS = 300
MAX_LINES = 5000
MAX_BYTES = 512 * 1024
DEFAULT_SECONDS = 120
DEFAULT_LINES = 2000
# Largest page a single fetch may return.
FETCH_LIMIT = 500
# Raw lines are dropped this long after a window ends, even if never cleared.
RETENTION_SECONDS = 180.0

# Why a window is in its current state; surfaced by status()/fetch().
REASON_RUNNING = ""
REASON_STOPPED = "stopped"
REASON_TIME = "time_limit"
REASON_CAP = "cap_reached"


class CaptureBusy(Exception):
    """A capture window is already open on this connection."""


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


class CaptureSession:
    """A single, bounded capture window for one Biscuit connection."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        max_seconds: int = MAX_SECONDS,
        max_lines: int = MAX_LINES,
        max_bytes: int = MAX_BYTES,
        retention: float = RETENTION_SECONDS,
    ) -> None:
        self._hass = hass
        self._ceil_seconds = max_seconds
        self._ceil_lines = max_lines
        self._max_bytes = max_bytes
        self._retention = retention
        self._buffer: CaptureBuffer | None = None
        self._running = False
        self._start = 0.0
        self._window_seconds = 0
        self._reason = REASON_RUNNING
        self._read = False
        self._cancel_stop: Callable[[], None] | None = None
        self._cancel_expiry: Callable[[], None] | None = None

    def start(self, *, seconds: int, lines: int) -> dict[str, Any]:
        """Open a window, clamped to the integration ceilings.

        Raises :class:`CaptureBusy` if a window is already open — one at a time.
        """
        if self._running:
            raise CaptureBusy("already_running")
        self._cancel_expiry_timer()  # a previous window's retention, if pending
        self._buffer = CaptureBuffer(
            max_lines=_clamp(int(lines), 1, self._ceil_lines), max_bytes=self._max_bytes
        )
        self._window_seconds = _clamp(int(seconds), 1, self._ceil_seconds)
        self._running = True
        self._read = False
        self._reason = REASON_RUNNING
        self._start = time.monotonic()
        self._cancel_stop = async_call_later(self._hass, self._window_seconds, self._on_timeout)
        return self.status()

    @callback
    def record(self, direction: str, line: str) -> None:
        """Store one tapped line if a window is open. Cheap; event-loop safe.

        The tap calls this for every assembled line (``rx``) and every command
        sent (``tx``); when no window is open it returns at once. A cap hit ends
        the window so it stops at a definite boundary.
        """
        if not self._running or self._buffer is None:
            return
        ms = int((time.monotonic() - self._start) * 1000)
        if not self._buffer.append(direction, line, ms) and self._buffer.truncated:
            self.stop(reason=REASON_CAP)

    @callback
    def _on_timeout(self, _now: datetime) -> None:
        self._cancel_stop = None
        self.stop(reason=REASON_TIME)

    def stop(self, *, reason: str = REASON_STOPPED) -> dict[str, Any]:
        """End the window (idempotent) and start the retention countdown."""
        if not self._running:
            return self.status()
        self._running = False
        self._reason = reason
        self._cancel_stop_timer()
        # Hold the captured lines briefly for the operator to fetch, then drop.
        self._cancel_expiry = async_call_later(self._hass, self._retention, self._on_expiry)
        return self.status()

    @callback
    def _on_expiry(self, _now: datetime) -> None:
        self._cancel_expiry = None
        self.clear()

    @property
    def running(self) -> bool:
        """Whether a window is open."""
        return self._running

    def first_read(self) -> bool:
        """True once for each window: its lines are about to be read."""
        first = self._buffer is not None and not self._read
        self._read = True
        return first

    def fetch(self, cursor: int, limit: int) -> dict[str, Any]:
        """Return a cursor page of captured items plus the running state."""
        if self._buffer is None:
            return {"items": [], "next": 0, "done": True, "running": False, "reason": ""}
        items, next_cursor, done = self._buffer.since(
            int(cursor), _clamp(int(limit), 1, FETCH_LIMIT)
        )
        return {
            "items": [
                {"seq": i.seq, "ms": i.ms, "dir": i.direction, "line": i.line} for i in items
            ],
            "next": next_cursor,
            "done": done,
            "running": self._running,
            "reason": self._reason,
        }

    def status(self) -> dict[str, Any]:
        """A JSON-safe snapshot of the window's state and the ceilings."""
        buf = self._buffer
        seconds_left = 0
        if self._running:
            seconds_left = max(0, self._window_seconds - int(time.monotonic() - self._start))
        return {
            "running": self._running,
            "started": buf is not None,
            "lines": buf.lines if buf is not None else 0,
            "bytes": buf.bytes if buf is not None else 0,
            "truncated": buf.truncated if buf is not None else False,
            "reason": self._reason,
            "seconds_left": seconds_left,
            "max_seconds": self._ceil_seconds,
            "max_lines": self._ceil_lines,
            "max_bytes": self._max_bytes,
        }

    def clear(self) -> dict[str, Any]:
        """Drop the captured lines and cancel any pending timers."""
        self._cancel_stop_timer()
        self._cancel_expiry_timer()
        self._running = False
        self._reason = REASON_RUNNING
        self._buffer = None
        return self.status()

    @callback
    def shutdown(self) -> None:
        """Drop everything on entry unload."""
        self.clear()

    def _cancel_stop_timer(self) -> None:
        if self._cancel_stop is not None:
            self._cancel_stop()
            self._cancel_stop = None

    def _cancel_expiry_timer(self) -> None:
        if self._cancel_expiry is not None:
            self._cancel_expiry()
            self._cancel_expiry = None
