"""One connection of a node, seen from the controller."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Final, NamedTuple

import msgspec
from aiohttp import web

from ..contracts import (
    ERROR_CODES,
    ContractError,
    DriverReport,
    ReceiverConfiguration,
    ReceiverLease,
    now,
)
from ..link.nodes import UP, Action, Done, Hello, Inventory, Order, Refusal, Report, Up
from ..link.wire import Throttle, Wire

_HELLO_S: Final = 10.0
#: Opening can mean to start a chip and to load a program into it.
_ORDER_S: Final = {Action.OPEN: 18.0, Action.CONFIGURE: 8.0, Action.CLOSE: 8.0}
#: Messages in a second. A node with 64 open radios sends 64; one that sends more
#: than this has to wait.
_PACE: Final = 200
#: What makes the database write counts as this many.
_DEAR: Final = 20
#: And so does each piece of this length, because reading it takes time as well.
_PIECE: Final = 4096


class _Waiting(NamedTuple):
    """An order that has not been answered."""

    lease: ReceiverLease
    answer: asyncio.Future[Done]


class NodeLink(Wire[Up]):
    """Knows which answers are awaited, and slows a node down that talks too much."""

    def __init__(
        self, node_id: str, socket: web.WebSocketResponse, clock: Callable[[], float]
    ) -> None:
        super().__init__(socket, UP, f"the node {node_id}")
        self.node_id = node_id
        self.heard_at = now()
        #: What the node has said about its drivers.
        self.drivers: tuple[DriverReport, ...] = ()
        self._throttle = Throttle(_PACE, clock)
        self._orders: dict[int, _Waiting] = {}
        self._last_order = 0

    async def hello(self) -> Hello:
        """The first message, which has to say who is there."""
        try:
            async with asyncio.timeout(_HELLO_S):
                message = await self.receive()
        except TimeoutError:
            message = None
        if not isinstance(message, Hello):
            raise ContractError("bad_record", "a node begins with hello")
        return message

    async def receive(self) -> Up | None:
        message = await super().receive()
        writes = isinstance(message, Inventory) or (
            isinstance(message, Report) and message.capabilities is not None
        )
        if writes:
            self._throttle.add(_DEAR)
        return message

    async def _came(self, length: int) -> None:
        self.heard_at = now()
        await self._throttle.wait()
        self._throttle.add(1 + length // _PIECE)

    async def order(
        self, lease: ReceiverLease, action: Action, wanted: ReceiverConfiguration | None = None
    ) -> Done:
        """Give an order and wait for the answer."""
        if self.over:
            raise ContractError("node_offline")
        number = self._give(lease, action, wanted)
        answer: asyncio.Future[Done] = asyncio.get_running_loop().create_future()
        self._orders[number] = _Waiting(lease, answer)
        try:
            async with asyncio.timeout(_ORDER_S[action]):
                return _understood(await answer, lease.device_id)
        except TimeoutError:
            if action is Action.OPEN:
                # It may still open, after we have said that it did not.
                self.send_close(lease)
            return Done(order=number, problem=Refusal(code="no_answer"))
        finally:
            del self._orders[number]

    def send_close(self, lease: ReceiverLease) -> None:
        """Order a radio closed that should not be open. Nobody waits for the answer."""
        self._give(lease, Action.CLOSE, None)

    def _give(
        self, lease: ReceiverLease, action: Action, wanted: ReceiverConfiguration | None
    ) -> int:
        self._last_order += 1
        self.send(
            Order(
                order=self._last_order,
                device_id=lease.device_id,
                term=lease.term,
                fence=lease.fence,
                action=action,
                wanted=wanted,
            )
        )
        return self._last_order

    def answered(self, done: Done) -> None:
        """Hand an answer to whoever waits for it, if anybody still does."""
        waiting = self._orders.get(done.order)
        if waiting is not None and not waiting.answer.done():
            waiting.answer.set_result(done)

    def forget_orders(self, lease: ReceiverLease, *, over: bool = False) -> None:
        """Whoever still waits for the radio under an older lease has lost it, and must
        not keep the new holder waiting. ``over`` says that this one has ended as well."""
        for number, (old, answer) in self._orders.items():
            pair, limit = (old.term, old.fence), (lease.term, lease.fence)
            lost = pair < limit or (over and pair == limit)
            if old.device_id == lease.device_id and lost and not answer.done():
                answer.set_result(Done(order=number, problem=Refusal(code="no_lease")))

    def end(self) -> None:
        """This connection is over. Whoever waits is told."""
        super().end()
        for number, (_, answer) in self._orders.items():
            if not answer.done():
                answer.set_result(Done(order=number, problem=Refusal(code="node_offline")))


def _understood(done: Done, device_id: str) -> Done:
    """An answer in words that are known here. A node may be newer, or tell nonsense."""
    problem, settings = done.problem, done.configuration
    if settings is not None and settings.device_id != device_id:
        problem, settings = Refusal(code="radio_failed", detail="it answers for another"), None
    elif problem is not None and problem.code not in ERROR_CODES:
        problem = Refusal(code="radio_failed", detail=problem.code)
    return msgspec.structs.replace(done, problem=problem, configuration=settings)
