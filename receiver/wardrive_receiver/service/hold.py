"""Nothing is written while the app's files are being copied for a backup.

The Supervisor copies the files of a running app one after the other. An index that is
written to meanwhile is copied half before and half after a change, and the copy may be
no index any more. So the Supervisor says when it begins and when it is done
(``backup_pre`` and ``backup_post`` in ``addon/config.yaml``), and in between every change
to the receiver's files waits. Reading goes on.

A change can have several steps, such as a new node and the line about it in the audit
trail. Nothing comes between them, neither a backup nor the exchange of the index
(:mod:`rebuild`), if :meth:`Hold.change` is around all of them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

_LOGGER = logging.getLogger(__name__)

# Seconds that a backup is given. If nobody says that it is done, uploads are taken
# again after that: a hook that did not run must not stop them for good.
LIMIT = 1800.0


class Hold:
    """Lets changes happen, or keeps them waiting. Lives on the event loop."""

    def __init__(self) -> None:
        self._changing: set[asyncio.Task[Any] | None] = set()
        self._no_change = asyncio.Event()
        self._no_change.set()
        self._over = asyncio.Event()
        self._over.set()
        self._timer: asyncio.TimerHandle | None = None
        self._began = 0.0

    @property
    def is_on(self) -> bool:
        return not self._over.is_set()

    @asynccontextmanager
    async def change(self) -> AsyncIterator[None]:
        """Around everything that writes. Waits until no backup is being made.

        Except within another one: a change that has begun is finished.
        """
        task = asyncio.current_task()
        if task in self._changing:
            yield
            return
        while self.is_on:
            await self._over.wait()
        self._changing.add(task)
        self._no_change.clear()
        try:
            yield
        finally:
            self._changing.discard(task)
            if not self._changing:
                self._no_change.set()

    async def settled(self) -> None:
        """Wait until the changes that have begun are done."""
        await self._no_change.wait()

    async def begin(self, wait: float) -> bool:
        """Let no other change begin. Return whether the last one ended in ``wait`` seconds."""
        loop = asyncio.get_running_loop()
        if self._timer is not None:
            self._timer.cancel()
        if not self.is_on:
            self._began = loop.time()
            self._over.clear()
        self._timer = loop.call_later(LIMIT, self._expire)
        try:
            await asyncio.wait_for(self._no_change.wait(), wait)
        except TimeoutError:
            return False
        return True

    def end(self) -> float | None:
        """Let changes happen again. Return how long they waited, or ``None``."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self.is_on:
            return None
        self._over.set()
        return asyncio.get_running_loop().time() - self._began

    def _expire(self) -> None:
        self.end()
        _LOGGER.warning(
            "nobody has said for %d minutes that the backup is done: uploads and changes are "
            "taken again",
            LIMIT // 60,
        )
