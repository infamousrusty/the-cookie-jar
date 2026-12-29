"""Keep a board at the scans that were chosen for it (a ``groups.Player``).

A board forgets. It restarts, loses power, or has a scan that ends by itself. So this
looks after it: it starts the scan again when the board was away, moves on when a turn is
over, and asks again where one request is one scan. Every command goes through the
dispatcher and its checks.

**The last word is somebody else's.** When any other command has gone to the board, this
ends by itself, and does not stop what that command began.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from .platform.dispatcher import EACH_SECONDS, Dispatcher
from .platform.errors import CommandError
from .platform.session import Phase
from .scans import Scan

log = logging.getLogger("biscuit_bridge.board_player")

LOOK_S = 0.5
# After a refusal, before the next scan is tried.
RETRY_S = 10.0
# For firmwares whose scan ends by itself: how often it is asked for. Long enough for the
# slowest of them, and for a person to use the device's own screen in between.
AGAIN_S: dict[str, float] = {"evil_m5": 60.0}

# The board is there and busy with what it was asked: not a refusal.
_STILL_AT_IT = "in_flight"
# The board was given too much lately. Nothing is wrong with the scan: it has to wait.
_TOO_SOON = "rate_limited"


@dataclass(frozen=True, slots=True)
class Status:
    """What a board is kept at."""

    scans: tuple[Scan, ...]
    turn: int  # the one that runs, or is due
    running: bool
    seconds: float
    left: float | None  # of this turn; ``None`` for a single scan
    waiting: str
    # Since when somebody else has the board, in seconds; ``None`` while nobody has.
    taken_over_age: float | None


class BoardPlayer:
    """The scans of one board on the platform layer."""

    def __init__(
        self,
        dispatcher: Dispatcher,
        device_id: str,
        *,
        again: float | None = None,
        look: float = LOOK_S,
        retry: float = RETRY_S,
    ) -> None:
        self._dispatcher = dispatcher
        self._device_id = device_id
        self._again = again
        self._look = look
        self._retry = retry
        self._task: asyncio.Task[None] | None = None
        self._ours = -1  # the count of commands after the last one from here
        self._board: object = None  # which link the scan was started on
        #: Why the scan that is due does not run, as an error code; "" while it does.
        self.waiting = ""
        self._scans: tuple[Scan, ...] = ()
        self._seconds = 0.0
        self._turn = 0
        self._started = 0.0
        self._given_up_at: float | None = None  # when somebody else took the board

    @property
    def playing(self) -> bool:
        return self._task is not None and not self._task.done()

    async def play(self, scans: tuple[Scan, ...], seconds: float) -> None:
        if not scans:
            raise ValueError("no scan")
        await self.end()
        waiting = ""
        try:
            await self._send(scans[0])
        except CommandError as err:
            if err.code != _TOO_SOON:
                raise
            # What was chosen last is what counts, so it is not lost: the board gets it
            # in a moment, unless somebody gives it something else until then.
            waiting, self._ours = err.code, self._dispatcher.sent(self._device_id)
        self._scans, self._seconds, self._turn = scans, seconds, 0
        self._started, self.waiting = asyncio.get_running_loop().time(), waiting
        self._task = asyncio.create_task(self._go_on())

    def status(self) -> Status | None:
        """Whose turn it is; ``None`` before the first scan and after ``stop``."""
        if not self._scans:
            return None
        now = asyncio.get_running_loop().time()
        ended = self._given_up_at
        return Status(
            scans=self._scans,
            turn=self._turn,
            running=ended is None and not self.waiting,
            seconds=self._seconds,
            left=max(0.0, self._started + self._seconds - now) if len(self._scans) > 1 else None,
            waiting=self.waiting,
            taken_over_age=None if ended is None else now - ended,
        )

    async def stop(self) -> None:
        await self.end()
        if self._ours >= 0 and not self._replaced():
            await self._dispatcher.stop(self._device_id)
        self._ours = -1

    async def end(self) -> None:
        """Start nothing more, and leave alone what the board is doing."""
        self._scans, self._given_up_at, self.waiting = (), None, ""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    # -- internals -------------------------------------------------------------

    def _replaced(self) -> bool:
        return self._dispatcher.sent(self._device_id) != self._ours

    def _link(self) -> tuple[Any, int] | None:
        """Which board is there and since when; ``None`` while none is ready."""
        session = self._dispatcher.session(self._device_id)
        if session is None or session.phase is not Phase.READY:
            return None
        if not session.transport.health().open:  # it asks again only when the board is back
            return None
        return session, session.links

    async def _send(self, scan: Scan) -> None:
        args = dict(part.split("=", 1) for part in scan.args.split(",") if part)
        board = self._link()
        before = self._dispatcher.sent(self._device_id)
        try:
            await self._dispatcher.dispatch(self._device_id, scan.key, args)
        finally:
            # Also when it failed on the way: the board may be running it.
            if self._dispatcher.sent(self._device_id) != before:
                self._ours = before + 1
        self._board = board

    async def _go_on(self) -> None:
        clock = asyncio.get_running_loop().time
        scans = self._scans
        # When to try again after a refusal.
        due: float | None = self._started + EACH_SECONDS if self.waiting else None
        while True:
            await asyncio.sleep(self._look)
            if self._replaced():
                log.info("%s was given something else to do", self._device_id)
                self._given_up_at, self.waiting = clock(), ""
                return
            now = clock()
            link = self._link()
            if link is None:
                # Away, or being asked who it is. It is started anew when it is back.
                self.waiting = "device_not_ready"
                continue
            if due is not None and now < due:
                continue
            over = len(scans) > 1 and now - self._started >= self._seconds
            again = self._again is not None and now - self._started >= self._again
            if due is None and link == self._board and not over and not again:
                self.waiting = ""
                continue
            if self.waiting != _TOO_SOON and (over or due is not None):
                self._turn = (self._turn + 1) % len(scans)
            try:
                await self._send(scans[self._turn])
            except CommandError as err:
                if err.code != _STILL_AT_IT:
                    pause = EACH_SECONDS if err.code == _TOO_SOON else self._retry
                    self.waiting, due = err.code, now + pause
                    continue
            except Exception as exc:
                log.debug("%s could not be written to (%s)", self._device_id, type(exc).__name__)
                self.waiting, due = "device_not_ready", now + self._retry
                continue
            self.waiting, due, self._started = "", None, now
