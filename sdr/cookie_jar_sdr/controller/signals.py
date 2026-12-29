"""What was heard, on its way to the disk and to the pages.

A band can be full of signals, and each of them is told of when it begins, once a minute,
and when it ends. So they are stored together, once a second. If the disk does not take
them, listening goes on.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from typing import Final

from ..contracts import SignalEvent
from ..interface.scans import EventPage
from ..store import History, StoreError, signals
from ..store.times import DAY
from .desk import Desk, Handler, Reply, Request

log = logging.getLogger(__name__)

_EVERY_S: Final = 1.0
#: How long to wait after the disk did not take something.
_AGAIN_S: Final = 10.0
#: So many can wait for the disk.
_MOST_WAITING: Final = 20_000
#: After so many it is looked at whether there are too many. The hourly housekeeping does
#: that as well, but in an hour a band full of noise can fill a disk.
_TRIM_AFTER: Final = 10_000


class Signals:
    """The way in, and the way out again."""

    def __init__(self, history: History, clock: Callable[[], float]) -> None:
        self._history = history
        self._clock = clock
        self._waiting: dict[str, SignalEvent] = {}
        self._due = clock()
        self._saving = asyncio.Lock()
        #: Stored since it was last looked at how many there are.
        self._stored = 0
        #: Called with every signal as it comes, for the pages.
        self.tell: Callable[[SignalEvent], None] = lambda _: None

    def handlers(self) -> dict[str, Handler]:
        return {"events.list": self.page}

    async def load(self) -> None:
        """End what was open when the controller stopped without a word."""
        cut = await self._history.run(signals.end_open)
        if cut:
            log.warning("%d signal(s) were cut off by the last stop", cut)

    def add(self, event: SignalEvent) -> None:
        """This is what there is to say about a signal now."""
        self.tell(event)
        if len(self._waiting) >= _MOST_WAITING and event.event_id not in self._waiting:
            return
        self._waiting[event.event_id] = event

    async def tick(self) -> None:
        """Store what waits, if it is time."""
        if self._waiting and self._clock() >= self._due:
            try:
                await self.save()
                self._due = self._clock() + _EVERY_S
            except StoreError as exc:
                log.warning("signals could not be stored, and it is tried again: %s", exc)
                self._due = self._clock() + _AGAIN_S

    async def save(self) -> None:
        """Store what waits."""
        # One after the other, or an older state could be stored over a newer one.
        async with self._saving:
            if not self._waiting:
                return
            some, self._waiting = self._waiting, {}
            try:
                await self._history.run(lambda c: signals.save(c, some.values()))
            except BaseException:
                # What has come since is newer.
                self._waiting = {**some, **self._waiting}
                raise
            self._stored += len(some)
            if self._stored >= _TRIM_AFTER:
                await self._history.run(signals.trim)
                self._stored = 0

    async def forget(self, at_us: int, days: int, devices: Iterable[str]) -> None:
        """Remove what is too old or too much, and what belongs to no radio any more."""
        known = tuple(devices)
        gone = await self._history.run(lambda c: signals.forget(c, at_us - days * DAY, known))
        if gone:
            log.info("%d signal(s) were removed from the history", gone)
        await self._history.empty_log()

    async def page(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        await self.save()
        query = request.query
        found = await self._history.run(lambda c: signals.page(c, query))
        full = len(found) == query.limit
        return Reply(EventPage(events=tuple(found), next=found[-1].event_id if full else None))
