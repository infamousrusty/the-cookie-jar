"""The stops that a Biscuit is still owed, and writing them before the link is let go.

A Biscuit goes on with what it was told to do until it is told to stop: nothing
says that the end of a link ends a scan or an attack as well. So whoever closes a
link on purpose writes the stop first that belongs to what was started (ADR-0047).

A stop counts as delivered when the Biscuit has answered it. Commands are written
without a response, and what the Bluetooth stack has taken over but not sent yet can
be lost with the link, so waiting for the answer is also what gets it there.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .catalogue import STOP_COMMANDS
from .commands import command_word
from .parser import RspFrame

# How long letting go may wait for that. A Biscuit answers within a tenth of a second.
STOP_LIMIT = 1.0
# As ``last_error``: what was started before the link was let go may still be running.
STOP_NOT_CONFIRMED = "stop_not_confirmed"
MAY_STILL_RUN = (
    "the Biscuit did not confirm the stop before it was let go: "
    "a scan or an attack that was started on it may still be running"
)

# These have a stop of their own; everything else is ended by the general one.
_OWN_STOPS = {"portalstart": "portalstop", "karmastart": "karmastop"}
_GENERAL_STOP = "stopscan"
# These end by themselves, or must not be interrupted.
_NOTHING_TO_STOP = frozenset(
    {
        "updateall",
        "bondclearall",
        "portallist",
        "portalcreds",
        "portalclearcreds",
        "portalremote",
        "portaldownload",
        "portaldelete",
    }
)


# An answer that has not come by then will not: the next one belongs to a later command.
ANSWER_WITHIN = 5.0
# Of one command, how many are remembered at most: the first and the latest ones.
_REMEMBERED = 8


@dataclass(eq=False)
class _Sent:
    """A command that was written, for as long as a stop is owed because of it."""

    word: str
    stop: str  # the stop that ends it; of a stop, the same
    at: float
    expecting: bool = True  # its answer


class OwedStops:
    """What one Biscuit was told to start and has not confirmed to have stopped.

    It outlives a link that was lost, because so may the scan or the attack. A stop is
    owed itself until it is answered: one that was written a moment ago can still be
    lost with the link.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._sent: list[_Sent] = []  # in the order in which they were written
        self._news = asyncio.Event()

    def __bool__(self) -> bool:
        return bool(self._sent)

    def writing(self, ble_command: str) -> None:
        """A command is about to be written. It may arrive even when that then fails."""
        word = command_word(ble_command)
        if word in _NOTHING_TO_STOP:
            return
        stop = word if word in STOP_COMMANDS else _OWN_STOPS.get(word, _GENERAL_STOP)
        self._sent.append(_Sent(word, stop, self._clock()))
        for one in [one for one in self._sent if one.word == word][1:-_REMEMBERED]:
            self._sent.remove(one)

    def answered(self, answer: RspFrame) -> None:
        """The Biscuit has taken a command, or rejected it. It answers them in order."""
        word, now = answer.command.lower(), self._clock()
        waiting = (s for s in self._sent if s.word == word and s.expecting)
        one = next((s for s in waiting if now - s.at <= ANSWER_WITHIN), None)
        if one is None:
            return
        one.expecting = False
        if answer.refusal is not None:
            self._sent.remove(one)  # it has started nothing, or stopped nothing
        elif word in STOP_COMMANDS:
            # What was started after this stop goes on.
            since = self._sent.index(one) + 1
            self._sent = [s for s in self._sent[:since] if s.stop != word] + self._sent[since:]
        self._news.set()

    def link_ended(self) -> None:
        """No answer comes any more to what was written on this link."""
        for one in self._sent:
            one.expecting = False
        self._news.set()

    def forget(self) -> None:
        """It is somebody else's business now."""
        self._sent.clear()

    async def deliver(self, send: Callable[[str], Awaitable[None]]) -> bool:
        """Write what is owed; whether the Biscuit has confirmed all of it.

        Takes ``STOP_LIMIT`` seconds at most, and raises only when its own task is
        cancelled. What was not confirmed stays owed.
        """
        # The general one last: it ends whatever the others do not know of.
        words = sorted({s.stop for s in self._sent}, key=lambda w: (w == _GENERAL_STOP, w))
        if not words:
            return True
        # Whatever goes wrong, the outcome is the same: it is not confirmed.
        try:
            async with asyncio.timeout(STOP_LIMIT):
                for word in words:
                    self.writing(f"CMD:{word}:")
                    await send(f"CMD:{word}:")
                while any(s.expecting and s.word in STOP_COMMANDS for s in self._sent):
                    self._news.clear()
                    await self._news.wait()
        except Exception:
            return False
        except asyncio.CancelledError:
            # The Bluetooth stack's own, unless this task was cancelled.
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            return False
        return not self._sent
