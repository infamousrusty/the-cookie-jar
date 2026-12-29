"""Which radios are connected.

Each driver looks in a process of its own. A library in C can crash or hang, also
because of what a server in the network says to it, and then the other drivers still
find theirs.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Mapping
from typing import Final

import msgspec

from ..contracts import DriverReport, FoundRadio
from ..drivers import TITLES
from .pipe import Found, FromChild
from .processes import Child

log = logging.getLogger(__name__)

#: A driver says something every second, unless its library hangs.
_SILENT_S: Final = 20.0
_AGAIN_S: Final = 2.0


def merge(lists: list[tuple[FoundRadio, ...]]) -> dict[str, FoundRadio]:
    """Every radio once, by its locator, also if more than one driver has found it."""
    found: dict[str, FoundRadio] = {}
    for radio in (radio for one in lists for radio in one):
        known = found.get(radio.locator)
        if known is not None:
            others = [name for name in radio.drivers if name not in known.drivers]
            radio = msgspec.structs.replace(
                known,
                drivers=(*known.drivers, *others),
                model=known.model or radio.model,
                chip=known.chip or radio.chip,
                firmware=known.firmware or radio.firmware,
            )
        found[radio.locator] = radio
    return {place: found[place] for place in sorted(found)}


class Search:
    """What the drivers see. Runs between :meth:`start` and :meth:`stop`."""

    def __init__(
        self, names: tuple[str, ...], environment: Mapping[str, str], changed: Callable[[], None]
    ) -> None:
        self._names = names
        self._environment = environment
        self._changed = changed
        self._seen: dict[str, Found] = {}
        self._tasks: list[asyncio.Task[None]] = []
        #: By locator. ``None`` until every driver has looked: "no radios" would not be
        #: true before that.
        self.radios: dict[str, FoundRadio] | None = None

    @property
    def reports(self) -> tuple[DriverReport, ...]:
        """How the drivers are, in the order of the settings."""
        return tuple(self._seen[name].driver for name in self._names if name in self._seen)

    def start(self) -> None:
        self._tasks = [asyncio.create_task(self._look(name)) for name in self._names]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _look(self, name: str) -> None:
        """Keep a process that looks with this driver, and start another when it fails."""
        while True:
            try:
                await self._look_once(name)
            except Exception:
                # Such as a machine that has no room for another process now.
                log.exception("no search with the driver %s", name)
            log.error("the driver %s has stopped, and begins again", name)
            # What it found a moment ago is more likely right than nothing.
            before = self._seen[name].radios if name in self._seen else ()
            failed = DriverReport(name=name, title=TITLES[name], problem="driver_failed")
            self._take(name, Found(radios=before, driver=failed))
            await asyncio.sleep(_AGAIN_S)

    async def _look_once(self, name: str) -> None:
        """Listen to one process, until it ends or falls silent."""
        over = asyncio.Event()

        def heard(_: Child, message: FromChild) -> None:
            if isinstance(message, Found):
                self._take(name, message)
            else:
                over.set()

        child = await Child.start(self._environment, heard, "find", name)
        try:
            while not over.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(over.wait(), 1.0)
                if asyncio.get_running_loop().time() - child.heard > _SILENT_S:
                    break
        finally:
            await child.stop()

    def _take(self, name: str, seen: Found) -> None:
        self._seen[name] = seen
        if self._seen.keys() == set(self._names):
            self.radios = merge([self._seen[known].radios for known in self._names])
            self._changed()
