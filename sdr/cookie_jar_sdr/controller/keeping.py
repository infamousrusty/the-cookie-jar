"""What was heard, on its way to the disk.

A band can be full of signals, and a busy airport fills a minute with hundreds of aircraft. So
what is heard is stored together, once a second. If the disk does not take it, listening goes
on.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Iterable
from typing import Final

from ..store import History, StoreError
from ..store.heard import Table, forget, trim
from ..store.times import DAY

log = logging.getLogger(__name__)

_EVERY_S: Final = 1.0
#: How long to wait after the disk did not take something.
_AGAIN_S: Final = 10.0
#: So many can wait for the disk.
_MOST_WAITING: Final = 20_000
#: After so many it is looked at whether there are too many. The hourly housekeeping does
#: that as well, but in an hour a band full of noise can fill a disk.
_TRIM_AFTER: Final = 10_000


class Keeper[R]:
    """The way in for one table. Of the same id only the newest state counts."""

    def __init__(
        self,
        history: History,
        table: Table,
        store: Callable[[sqlite3.Connection, Iterable[R]], None],
        clock: Callable[[], float],
    ) -> None:
        self._history = history
        self._table = table
        self._store = store
        self._clock = clock
        self._waiting: dict[str, R] = {}
        self._due = clock()
        self._saving = asyncio.Lock()
        #: Stored since it was last looked at how many there are.
        self._stored = 0

    def keep(self, key: str, record: R) -> None:
        """This is what there is to say now under this id."""
        if len(self._waiting) >= _MOST_WAITING and key not in self._waiting:
            return
        self._waiting[key] = record

    async def tick(self) -> None:
        """Store what waits, if it is time."""
        if self._waiting and self._clock() >= self._due:
            try:
                await self.save()
                self._due = self._clock() + _EVERY_S
            except StoreError as exc:
                name = self._table.name
                log.warning("%s could not be stored, and it is tried again: %s", name, exc)
                self._due = self._clock() + _AGAIN_S

    async def save(self) -> None:
        """Store what waits."""
        # One after the other, or an older state could be stored over a newer one.
        async with self._saving:
            if not self._waiting:
                return
            some, self._waiting = self._waiting, {}
            try:
                await self._history.run(lambda c: self._store(c, some.values()))
            except BaseException:
                # What has come since is newer.
                self._waiting = {**some, **self._waiting}
                raise
            self._stored += len(some)
            if self._stored >= _TRIM_AFTER:
                await self._history.run(lambda c: trim(c, self._table))
                self._stored = 0

    async def forget(self, at_us: int, days: int, devices: Iterable[str]) -> None:
        """Remove what is too old or too much, and what belongs to no radio any more."""
        known, table = tuple(devices), self._table
        gone = await self._history.run(lambda c: forget(c, table, at_us - days * DAY, known))
        if gone:
            log.info("%d %s were removed from the history", gone, table.name)
        await self._history.empty_log()
