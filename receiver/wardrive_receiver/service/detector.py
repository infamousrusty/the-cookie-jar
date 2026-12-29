"""Has every upload looked at by the detection modules, one after the other.

It happens after an upload is stored and answered, so nobody who sends waits for it, and a
module that fails costs its own findings and nothing else. Reading takes no lock; what was
found is stored in one short transaction.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ..database import WardriveDatabase
from ..detection.decisions import Decisions
from ..detection.store import MODULES
from .home import FindingEvents

_LOGGER = logging.getLogger(__name__)

#: Seconds until it is looked whether something was missed.
PAUSE = 300.0
#: Between two uploads, for whoever else wants to write.
BETWEEN = 0.02


@dataclass(slots=True)
class Health:
    """How a module has done since the start."""

    uploads: int = 0
    found: int = 0
    failed: int = 0
    #: What went wrong with the last upload. Empty is that nothing did.
    error: str = ""


class Detector:
    def __init__(
        self,
        decisions: Decisions,
        *,
        database: Callable[[], WardriveDatabase | None],
        read: Callable[..., Awaitable[Any]],
        change: Callable[..., Awaitable[Any]],
        has_room: Callable[[], bool] = lambda: True,
        events: FindingEvents | None = None,
    ) -> None:
        self.decisions = decisions
        self._database = database
        self._read = read
        self._change = change
        self._has_room = has_room
        self._events = events
        self._wanted = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.health = {module.name: Health() for module in MODULES}
        self.last_run: str | None = None

    def start(self) -> None:
        self._wanted.set()
        self._task = asyncio.create_task(self._go_on())

    def look_soon(self) -> None:
        self._wanted.set()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _go_on(self) -> None:
        while True:
            try:
                async with asyncio.timeout(PAUSE):
                    await self._wanted.wait()
            except TimeoutError:
                pass
            self._wanted.clear()
            try:
                while await self.look_at_one():
                    await asyncio.sleep(BETWEEN)
            except Exception as err:
                # It has to go on, whatever it was. Mostly there is no index now, or it is
                # being made anew. It is tried again.
                _LOGGER.warning("no upload was looked at: error=%s", type(err).__name__)

    async def look_at_one(self) -> bool:
        """Look at the next upload. Return whether there was one."""
        database = self._database()
        # On a full disk the last bytes are for deleting what is due, which makes room.
        if database is None or not await self._read(self._has_room):
            return False
        looked = await self._read(database.look_for_findings_sync)
        if looked is None:
            return False
        for name, (count, error) in looked.modules.items():
            health = self.health[name]
            health.uploads += 1
            health.found += count
            health.error = error
            if error:
                health.failed += 1
                _LOGGER.error(
                    "a detection module failed: module=%s upload_id=%s error=%s",
                    *(name, looked.upload.id, error),
                )
        if self._database() is database:
            keys = await self._change(
                database.store_findings_sync, looked.upload, looked.found, self.decisions
            )
            if self._events is not None and keys:
                self._events.add(
                    await self._read(database.new_findings_sync, keys), datetime.now(UTC)
                )
        self.last_run = datetime.now(UTC).isoformat(timespec="seconds")
        return True

    def about(self) -> list[dict[str, Any]]:
        return [
            {
                "name": name,
                "uploads": one.uploads,
                "found": one.found,
                "failed": one.failed,
                "error": one.error,
                "state": "failing" if one.error else "working" if one.uploads else "waiting",
            }
            for name, one in self.health.items()
        ]
