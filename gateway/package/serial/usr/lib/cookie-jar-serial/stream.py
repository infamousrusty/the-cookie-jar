"""One device in use: what it says is numbered and kept, what it is told is checked."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from enum import StrEnum
from typing import Final

from boards import Board
from lines import is_stop, may_send

#: The last that a device has said stays here, so that the app can ask for it again.
KEPT: Final = 1024 * 1024
#: What is over ``KEPT`` goes in pieces of this size and not with every byte.
SLACK: Final = 64 * 1024
READ_SIZE: Final = 4096
OPEN_TIMEOUT_S: Final = 5.0
WRITE_TIMEOUT_S: Final = 5.0
#: How long a connection stays after the last line, so that ser2net passes it on.
LINGER_S: Final = 0.3
#: What ser2net says to a second connection, at once, before it closes it.
BUSY: Final = b"Port already in use"
BUSY_WITHIN_S: Final = 0.2
#: Enough for a whole script of commands, far below what floods a board.
BURST: Final = 4096
BYTES_PER_S: Final = 4096
#: What ends an attack on these firmwares. The empty line comes first: half a line may
#: wait on the board, and whatever comes next would complete it.
ENDINGS: Final = b"\nstop\nstopscan\n"


class Mode(StrEnum):
    LISTEN = "listen"  # the device is sent nothing
    COMMANDS = "commands"  # the lines in ``lines.py`` and nothing else
    FULL = "full"  # anything, while somebody at the gateway allows it


class Refusal(Exception):
    """Why something was not done, in a word for the app."""


class Stream:
    """The connection to the ser2net of one device."""

    def __init__(self, number: int, board: Board, mode: Mode, stops: tuple[str, ...] = ()) -> None:
        if not all(is_stop(line) for line in stops):
            raise Refusal("not_a_stop")
        self.number = number
        self.board = board
        self.mode = mode
        self.ended = ""
        #: When the app went away, in the loop's time. ``None`` while it is there.
        self.left_at: float | None = None
        #: Set whenever there is something new to pass on.
        self.news = asyncio.Event()
        self._stops = "".join(f"{line}\n" for line in stops).encode()
        self._writer: asyncio.StreamWriter | None = None
        self._reading: asyncio.Task[None] | None = None
        self._writing = asyncio.Lock()
        self._kept = bytearray()
        #: The numbers of the first byte that is kept, and of the next one for the app.
        self._first = self._next = 0
        self._allowance = float(BURST)
        self._counted = 0.0

    async def open(self) -> None:
        """Connect. ser2net may still be busy with letting go of the connection before.

        It takes one at a time, so once this succeeds, nothing that was sent over an
        earlier connection can reach the device any more.
        """
        deadline = asyncio.get_running_loop().time() + OPEN_TIMEOUT_S
        while True:
            try:
                async with asyncio.timeout_at(deadline):
                    reader, writer = await asyncio.open_unix_connection(self.board.socket)
                    first = b""
                    try:
                        with contextlib.suppress(TimeoutError):
                            async with asyncio.timeout(BUSY_WITHIN_S):
                                first = await reader.read(READ_SIZE)
                                if not first or first.startswith(BUSY):
                                    raise BlockingIOError
                    except BaseException:
                        writer.close()
                        raise
                break
            except BlockingIOError:
                await asyncio.sleep(BUSY_WITHIN_S)
            except (OSError, TimeoutError) as error:
                raise Refusal("not_there") from error
        # A device that does not read is to be noticed, not to be written ahead for.
        writer.transport.set_write_buffer_limits(0)
        writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        self._writer = writer
        self._keep(first)
        self._reading = asyncio.create_task(self._read(reader))

    async def close(self) -> None:
        """Stop the scan that the app started, and let go of the device.

        Not enough for what was unlocked: see ``Guard._end_what_was_unlocked``.
        """
        if self.mode is Mode.COMMANDS and self._stops and not self.ended:
            await self.last_words(self._stops)
        self._end("closed")
        if self._writer:
            self._writer.transport.abort()
        if self._reading:
            self._reading.cancel()
            await asyncio.wait([self._reading])

    async def last_words(self, data: bytes) -> bool:
        """Whether ser2net took them and had time to pass them on."""
        try:
            await self._put(data)
        except Refusal:
            return False
        await asyncio.sleep(LINGER_S)
        return not self.ended

    # What the device says

    async def _read(self, reader: asyncio.StreamReader) -> None:
        try:
            while data := await reader.read(READ_SIZE):
                self._keep(data)
        except OSError:
            pass
        self._end("unplugged")

    def _keep(self, data: bytes) -> None:
        self._kept += data
        if (over := len(self._kept) - KEPT) > SLACK:
            del self._kept[:over]
            self._first += over
        self.news.set()

    def _end(self, why: str) -> None:
        self.ended = self.ended or why
        self.news.set()

    def seek(self, position: int) -> int:
        """Go on from ``position``, or from the first byte after it that is still here."""
        self._next = min(max(position, self._first), self._first + len(self._kept))
        return self._next

    def next_piece(self) -> tuple[int, bytes] | None:
        """What the app has not been sent yet, and the number of its first byte."""
        at = max(self._next, self._first)
        data = bytes(self._kept[at - self._first :][:READ_SIZE])
        self._next = at + len(data)
        return (at, data) if data else None

    # What the device is told

    async def write(self, data: bytes) -> None:
        if self.mode is Mode.LISTEN:
            raise Refusal("only_listening")
        if self.mode is Mode.COMMANDS and not may_send(data):
            raise Refusal("not_on_the_list")
        now = asyncio.get_running_loop().time()
        self._allowance = min(BURST, self._allowance + (now - self._counted) * BYTES_PER_S)
        self._counted = now
        if len(data) > self._allowance:
            raise Refusal("too_fast")
        self._allowance -= len(data)
        await self._put(data)

    async def _put(self, data: bytes) -> None:
        async with self._writing:
            if self.ended or not self._writer:
                raise Refusal("not_there")
            try:
                self._writer.write(data)
                async with asyncio.timeout(WRITE_TIMEOUT_S):
                    await self._writer.drain()
            except (OSError, TimeoutError) as error:
                # Part of it may be out, and the next line must not complete it.
                self._end("write_failed")
                raise Refusal("not_there") from error
