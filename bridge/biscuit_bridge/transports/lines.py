"""Lines of text over any link (contract v1; ADR-0026, ADR-0070)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from ..board_links import may_send
from ..debug_log import Said, shape
from ..stream import LineAssembler
from .link import MAX_BACKOFF_S, KeptLink, LinkOpener

log = logging.getLogger("biscuit_bridge.transport")


class LineTransport(KeptLink):
    """A :class:`~biscuit_bridge.transports.base.Transport` over any link.

    It gives the bytes no meaning. The adapter decodes the lines, and the session applies
    its budgets to them.
    """

    __slots__ = ("_lines",)

    def __init__(
        self, opener: LinkOpener, *, name: str, max_backoff: float = MAX_BACKOFF_S
    ) -> None:
        super().__init__(opener, name=name, max_backoff=max_backoff)
        self._lines = LineAssembler()

    def _started(self) -> None:
        self._lines.reset()

    async def write_line(self, data: bytes, timeout: float) -> None:
        """Write what the adapter encoded, its line ends included."""
        if log.isEnabledFor(logging.DEBUG):
            for line in data.decode("utf-8", "replace").splitlines():
                # One from the list of commands is known, and an argument to one may be a name.
                shown = Said(line) if may_send(line) else shape(line)
                log.debug("link %d > %s", self.number, shown)
        await self._put(data, timeout)

    async def lines(self) -> AsyncIterator[str]:
        async for chunk in self._chunks():
            for line in self._lines.feed(chunk):
                if log.isEnabledFor(logging.DEBUG):
                    log.debug("link %d < %s", self.number, shape(line))
                yield line
