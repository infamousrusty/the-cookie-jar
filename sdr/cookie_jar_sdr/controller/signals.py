"""The signals that were heard, on their way to the disk and to the pages. Each of them is told
of when it begins, once a minute, and when it ends."""

from __future__ import annotations

import logging
from collections.abc import Callable

from ..contracts import SignalEvent
from ..interface.scans import EventPage
from ..store import History, signals
from .desk import Desk, Handler, Reply, Request
from .keeping import Keeper

log = logging.getLogger(__name__)


class Signals:
    """The way in, and the way out again."""

    def __init__(self, history: History, clock: Callable[[], float]) -> None:
        self._history = history
        self.keeper = Keeper(history, signals.TABLE, signals.save, clock)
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
        self.keeper.keep(event.event_id, event)

    async def page(self, desk: Desk, request: Request) -> Reply:
        await desk.look(request, lambda on: None)
        await self.keeper.save()
        query = request.query
        found = await self._history.run(lambda c: signals.page(c, query))
        full = len(found) == query.limit
        return Reply(EventPage(events=tuple(found), next=found[-1].event_id if full else None))
