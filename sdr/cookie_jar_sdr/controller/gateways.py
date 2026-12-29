"""Gateways with serial devices, handed on to the part of the app that works with them.

The controller knows which machine may come in, and the bridge of the app knows what to say to
a board. So a connection is let in here like that of a radio, and then goes to the bridge at a
socket of its own. Nothing here reads what goes over it, and the bridge gets no more than the
machine's id and name with it (``docs/gateway/serial-messages.md``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Final
from urllib.parse import quote

from aiohttp import ClientWebSocketResponse, web

from ..contracts import ContractError
from ..link.between import pass_on
from ..link.nodes import GATEWAY_HEADER, GATEWAY_NAME_HEADER, HEARTBEAT_S, SERIAL_PATH
from ..link.ways import Local, Unreachable
from ..link.wire import new_socket
from ..store.nodes import Admission, NodeRow

log = logging.getLogger(__name__)

#: The bridge starts together with the controller, and has to be there by then.
_BRIDGE_S: Final = 5.0


class Gateways:
    """One connection for each machine. The newest one counts: the other is what a broken line
    left behind."""

    def __init__(
        self,
        bridge: Path,
        node: Callable[[str], NodeRow | None],
        seen: Callable[[str], Awaitable[None]],
    ) -> None:
        self._bridge = bridge
        self._node = node
        #: Told of a node when its serial devices come and go.
        self._seen = seen
        self._ends: dict[str, asyncio.Event] = {}
        #: Those of the ends whose connection is made.
        self._made: set[asyncio.Event] = set()

    def connected(self, node_id: str) -> bool:
        return self._ends.get(node_id) in self._made

    async def serve(self, request: web.Request, node_id: str) -> web.StreamResponse:
        """Pass on until either side ends it, or the machine is shut out."""
        with self._place(node_id) as end:
            # What counts is what holds now. An administrator who decides later finds the place
            # of this connection, and ends it, also while it is still being made.
            node = self._node(node_id)
            if node is None or node.admission is not Admission.ADMITTED:
                raise ContractError("node_not_admitted")
            async with self._to_bridge(node) as inner:
                if end.is_set():
                    raise ContractError("node_not_admitted")
                log.info("the serial devices of the node %s are connected", node_id)
                self._made.add(end)
                try:
                    await self._seen(node_id)
                    return await pass_on(request, inner, new_socket(HEARTBEAT_S), end)
                finally:
                    self._made.discard(end)
                    log.info("the serial devices of the node %s are gone", node_id)
                    await self._seen(node_id)

    @contextlib.contextmanager
    def _place(self, node_id: str) -> Iterator[asyncio.Event]:
        self.end(node_id)
        end = self._ends[node_id] = asyncio.Event()
        try:
            yield end
        finally:
            if self._ends.get(node_id) is end:
                del self._ends[node_id]

    @contextlib.asynccontextmanager
    async def _to_bridge(self, node: NodeRow) -> AsyncIterator[ClientWebSocketResponse]:
        # A name can have any letter in it, and a header cannot.
        headers = {GATEWAY_HEADER: node.node_id, GATEWAY_NAME_HEADER: quote(node.name)}
        async with Local(self._bridge) as way:
            try:
                async with asyncio.timeout(_BRIDGE_S):
                    inner = await way.connect(headers, path=SERIAL_PATH)
            except (Unreachable, TimeoutError):
                raise ContractError("unavailable") from None
            try:
                yield inner
            finally:
                await inner.close()

    def end(self, node_id: str) -> None:
        if (end := self._ends.get(node_id)) is not None:
            end.set()

    def end_all(self) -> None:
        for end in self._ends.values():
            end.set()
