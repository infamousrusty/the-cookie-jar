"""A WebSocket between two services, on which short messages go.

What must arrive goes in order. Of a note only the newest counts, so however slow the
reader is, notes never pile up.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Callable, Hashable
from typing import Annotated, Final

import msgspec
from aiohttp import ClientWebSocketResponse, WSMsgType, web
from msgspec import Meta

from ..contracts import Part
from .nodes import LARGEST_MESSAGE, read, write

log = logging.getLogger(__name__)

#: Messages that may wait for a reader that is slow. Beyond that the connection is
#: closed. What still counts is sent when there is one again.
_WAITING: Final = 256
#: How long the last messages have to leave once the connection shall end.
_LAST_WORDS_S: Final = 1.0


#: Of what a message or a frame is about.
Numbered = Annotated[int, Meta(ge=0, le=2**32 - 1)]


class Took(Part, frozen=True, kw_only=True, tag_field="type", tag="took"):
    """This frame and those before it have arrived."""

    number: Numbered
    sequence: Numbered


class Wire[M: msgspec.Struct]:
    """Either end of such a connection."""

    def __init__(
        self,
        socket: web.WebSocketResponse | ClientWebSocketResponse,
        incoming: dict[str, type[M]],
        name: str,
        *,
        strict: bool = False,
    ) -> None:
        self._socket = socket
        self._incoming = incoming
        self._name = name
        self._strict = strict
        self._waiting: deque[str] = deque()
        self._notes: dict[Hashable, msgspec.Struct] = {}
        self._news = asyncio.Event()
        self._over = asyncio.Event()

    @property
    def over(self) -> bool:
        """Whether this connection has ended or is about to."""
        return self._over.is_set()

    @property
    def waiting(self) -> int:
        """How many messages have not left yet."""
        return len(self._waiting)

    async def receive(self) -> M | None:
        """The next message of a known kind, or ``None`` at the end."""
        while True:
            message = await self._socket.receive()
            if message.type is WSMsgType.TEXT:
                await self._came(len(message.data))
                known = read(message.data, self._incoming, strict=self._strict)
                if known is not None:
                    return known
            elif message.type is WSMsgType.BINARY:
                await self._came(len(message.data))
                self._frame_came(message.data)
                if self.over:
                    return None
            else:
                return None

    async def _came(self, length: int) -> None:
        """Something has arrived, of whatever kind. Can be used to slow a sender down."""

    def _frame_came(self, raw: bytes) -> None:
        """What is no text has arrived. On most connections nothing like that goes."""
        self.end()

    def _next_frame(self) -> bytes | None:
        """What to send while no message waits, if anything."""
        return None

    def send(self, message: msgspec.Struct) -> None:
        """Send this after everything before it. Does not wait."""
        if self.over:
            return
        if len(self._waiting) >= _WAITING:
            log.warning("%s does not read; the connection is closed", self._name)
            self.end()
            return
        self._waiting.append(write(message))
        self._news.set()

    def note(self, key: Hashable, message: msgspec.Struct) -> None:
        """Send this once no message waits. If a note with this key has not left yet, this
        one goes in its place."""
        if not self.over:
            self._notes[key] = message
            self._news.set()

    def take_back(self, key: Hashable) -> bool:
        """Do not send this note any more. Gives whether it was still here."""
        return self._notes.pop(key, None) is not None

    def end(self) -> None:
        """Close the connection once the messages that wait have been sent."""
        self._over.set()
        self._news.set()

    async def write_until_over(self) -> None:
        """Send what waits, until the connection ends from either side."""
        writer = asyncio.create_task(self._write())
        over = asyncio.create_task(self._over.wait())
        try:
            await asyncio.wait({writer, over}, return_when=asyncio.FIRST_COMPLETED)
            self.end()
            await asyncio.wait({writer}, timeout=_LAST_WORDS_S)
        finally:
            over.cancel()
            writer.cancel()
            with contextlib.suppress(ConnectionError, RuntimeError):
                await self._socket.close()

    async def _write(self) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            while True:
                if self._waiting:
                    await self._socket.send_str(self._waiting.popleft())
                elif self.over:
                    return
                elif self._notes:
                    await self._socket.send_str(write(self._notes.pop(next(iter(self._notes)))))
                elif (frame := self._next_frame()) is not None:
                    await self._socket.send_bytes(frame)
                else:
                    self._news.clear()
                    await self._news.wait()


class Throttle:
    """Slows a sender down that sends more in a second than it may."""

    def __init__(self, most: int, clock: Callable[[], float]) -> None:
        self._most = most
        self._clock = clock
        self._second = clock()
        self._heard = 0

    def add(self, cost: int) -> None:
        self._heard += cost

    async def wait(self) -> None:
        """Until the sender may be listened to again."""
        passed = self._clock() - self._second
        if passed < 1 and self._heard < self._most:
            return
        if passed < 1:
            await asyncio.sleep(1 - passed)
        self._heard, self._second = 0, self._clock()


def new_socket(heartbeat: float, largest: int = LARGEST_MESSAGE) -> web.WebSocketResponse:
    """The listening end: short messages, no compression, pings."""
    return web.WebSocketResponse(
        heartbeat=heartbeat, max_msg_size=largest, compress=False, timeout=2.0
    )
