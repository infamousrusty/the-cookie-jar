"""One capture at a time: start it, stop it, review it, download what was chosen.

A line is redacted the moment it arrives and only the redacted form is kept, so
this process never holds a raw transcript, and nothing here is written to disk.
A finished capture is held in memory until it is discarded, replaced, or
``retention_seconds`` old.

A download holds the lines the operator picked, and no others.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .redact import RedactedLine, Redactor

log = logging.getLogger("biscuit_bridge.capture")

# A capture is a sample to write a decoder from, not a log. A request for more
# is cut down to these. A Bluetooth scan was measured at 35 lines and 4 KB a
# second, so the longest capture fits; the integration allows no more than this.
MAX_SECONDS = 120
MAX_LINES = 5000
MAX_BYTES = 512 * 1024
RETENTION_SECONDS = 900.0
# A source ends by itself when its time is up. This is how much longer it is
# given before it is taken to be stuck.
_GRACE_SECONDS = 20.0

SENT = "tx"
RECEIVED = "rx"

# Why a capture ended. A source gives the first three.
ENDED_STOPPED = "stopped"
ENDED_TIME = "time_limit"
ENDED_FULL = "cap_reached"
ENDED_LOST = "interrupted"
# Said in the file too: whoever reads it did not see the page.
_CUT_SHORT = {
    ENDED_FULL: ", cut short at the size limit",
    ENDED_LOST: ", cut short when the source was lost",
}


class CaptureError(Exception):
    """A request was refused. ``code`` is a fixed snake_case token."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class RawLine:
    """A line as the source saw it. Personal data: redact it, never keep it."""

    ms: int  # since the capture started
    direction: str  # RECEIVED or SENT
    text: str


class CaptureSource(Protocol):
    """Where the lines of one capture come from. Used once, then closed."""

    async def start(self, seconds: int, lines: int) -> None:
        """Begin. Raises, with nothing left running, when it cannot."""

    def lines(self) -> AsyncIterator[RawLine]:
        """The lines, ending when the source is stopped or has reached a limit."""

    async def stop(self, *, now: bool = False) -> None:
        """Come to an end. ``lines`` still gives what was already taken.

        A source may take a few seconds more to record how the device stops,
        but not when it is to be ``now``.
        """

    async def close(self) -> None:
        """Drop every raw line the source holds and undo what ``start`` began."""

    @property
    def ended(self) -> str:
        """Why ``lines`` ended, one of the ``ENDED_`` constants."""


class State(StrEnum):
    IDLE = "idle"
    STARTING = "starting"
    RUNNING = "running"
    READY = "ready"


@dataclass(frozen=True, slots=True)
class CapturedLine:
    ms: int
    direction: str
    line: RedactedLine


class CaptureService:
    """At most one capture, running or finished."""

    def __init__(
        self,
        *,
        retention_seconds: float = RETENTION_SECONDS,
        grace_seconds: float = _GRACE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._retention = retention_seconds
        self._grace = grace_seconds
        self._clock = clock
        self._state = State.IDLE
        self._source: CaptureSource | None = None
        self._task: asyncio.Task[None] | None = None
        self._lines: list[CapturedLine] = []
        self._bytes = 0
        self._ended = ""
        self._released = True
        self._deadline = 0.0
        self._stopping = False
        self._ready_at = 0.0

    def status(self) -> dict[str, object]:
        """The state of the capture. Holds no line."""
        self._expire()
        now = self._clock()
        running = self._state is State.RUNNING
        ready = self._state is State.READY
        return {
            "state": str(self._state),
            "lines": len(self._lines),
            "flagged": sum(1 for item in self._lines if item.line.flagged),
            "ended": self._ended,
            # False when the source could not be closed: whatever it had running
            # on the device may still be.
            "released": self._released,
            # The time is up or a stop was asked for; the last lines are awaited.
            "ending": running and (self._stopping or now >= self._deadline),
            "seconds_left": max(0, round(self._deadline - now)) if running else None,
            "expires_in": max(0, round(self._ready_at + self._retention - now)) if ready else None,
        }

    async def start(self, source: CaptureSource, *, seconds: int, lines: int = MAX_LINES) -> None:
        """Start a capture, replacing a finished one."""
        self._expire()
        if self._state in (State.STARTING, State.RUNNING):
            raise CaptureError("already_running")
        seconds = max(1, min(seconds, MAX_SECONDS))
        lines = max(1, min(lines, MAX_LINES))
        self._discard()
        self._state = State.STARTING
        try:
            await source.start(seconds, lines)
        except BaseException:
            self._state = State.IDLE
            raise
        self._source = source
        self._state = State.RUNNING
        self._stopping = False
        self._deadline = self._clock() + seconds
        self._task = asyncio.create_task(self._run(source, seconds, lines))

    async def stop(self, *, now: bool = False) -> None:
        """End a running capture and wait until it can be reviewed.

        ``now`` leaves out what the source would still record of the end.
        """
        task, source = self._task, self._source
        if self._state is not State.RUNNING or task is None or source is None:
            return
        self._stopping = True
        try:
            await source.stop(now=now)
        except Exception as exc:
            # It cannot be told to stop, so stop listening to it.
            log.warning("capture source did not stop: %s", type(exc).__name__)
            task.cancel()
        await asyncio.wait({task}, timeout=self._grace)
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
        if self._task is task:  # cancelled before it had taken its first step
            await self._close(source)
            self._settle(ENDED_LOST)

    def review(self) -> list[CapturedLine]:
        """Every line of a finished capture, redacted."""
        self._expire()
        if self._state is not State.READY:
            raise CaptureError("not_ready")
        return list(self._lines)

    def download(self, include: set[int]) -> bytes:
        """The chosen lines as a text file: milliseconds, direction and line, tab separated."""
        lines = self.review()
        if not include:
            raise CaptureError("nothing_selected")
        if min(include) < 0 or max(include) >= len(lines):
            raise CaptureError("bad_selection")
        rows = (lines[index] for index in sorted(include))
        body = "".join(f"{row.ms}\t{row.direction}\t{row.line.text}\n" for row in rows)
        header = (
            "# cookie-jar capture v1, redacted\n"
            f"# {len(include)} of {len(lines)} lines{_CUT_SHORT.get(self._ended, '')}\n"
            "# ms\tdirection\tline\n"
        )
        return (header + body).encode()

    def clear(self) -> None:
        """Discard a finished capture."""
        if self._state in (State.STARTING, State.RUNNING):
            raise CaptureError("already_running")
        self._discard()

    async def aclose(self) -> None:
        """Stop and discard everything; the app is shutting down."""
        await self.stop(now=True)
        self._discard()

    # -- internals -------------------------------------------------------------

    async def _run(self, source: CaptureSource, seconds: int, limit: int) -> None:
        ended = ENDED_LOST
        redactor = Redactor()
        try:
            async with asyncio.timeout(seconds + self._grace):
                async for raw in source.lines():
                    if not self._take(redactor, raw, limit):
                        ended = ENDED_FULL
                        break
                else:
                    ended = source.ended
        except Exception as exc:  # TimeoutError included; keep what was captured
            log.warning("capture ended early: %s", type(exc).__name__)
        finally:
            # Closed first: a capture started next must not be what is cleared.
            await self._close(source)
            self._settle(ended)

    async def _close(self, source: CaptureSource) -> None:
        try:
            await source.close()
        except Exception as exc:  # the source drops its lines by itself later
            self._released = False
            log.warning("capture source not closed: %s", type(exc).__name__)

    def _settle(self, ended: str) -> None:
        self._ended = ended
        self._ready_at = self._clock()
        self._state = State.READY
        self._source = self._task = None

    def _take(self, redactor: Redactor, raw: RawLine, limit: int) -> bool:
        """Redact and keep one line, or say that there is no room for it."""
        size = len(raw.text.encode("utf-8", "replace"))
        if len(self._lines) >= limit or self._bytes + size > MAX_BYTES:
            return False
        redact = redactor.redact_command if raw.direction == SENT else redactor.redact
        self._bytes += size
        self._lines.append(CapturedLine(raw.ms, raw.direction, redact(raw.text)))
        return True

    def _expire(self) -> None:
        if self._state is State.READY and self._clock() - self._ready_at >= self._retention:
            self._discard()

    def _discard(self) -> None:
        self._state = State.IDLE
        self._lines = []
        self._bytes = 0
        self._ended = ""
        self._released = True
