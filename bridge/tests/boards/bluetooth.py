"""A board's console over Bluetooth, as far as the integration uses a connection.

Written from the firmwares' sources (Bruce 1.17 ``BLESerialService.cpp``, GhostESP 2.2.2
``ble_bridge_manager.c``) and not from the code under test.
"""

from __future__ import annotations

import asyncio
import struct
from collections.abc import Callable
from contextlib import suppress

from .board import Board

HEADER = struct.Struct("<2sBBBBIH")
CMD, ACK, DATA, END, ERR = 1, 2, 3, 4, 5


class Nordic:
    """Bruce: what is written is typed, and what is printed is notified."""

    SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
    WRITE = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
    NOTIFY = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"

    def __init__(self, board: Board, gone: Callable[[object], None], mtu: int = 64) -> None:
        self.board = board
        self.mtu_size = mtu
        self.connected = True
        self.writes: list[bytes] = []
        self._gone = gone
        self._notify: Callable[[object, bytearray], None] | None = None
        self._pump: asyncio.Task[None] | None = None

    async def start_notify(self, char: str, callback: Callable[[object, bytearray], None]) -> None:
        assert char == self.NOTIFY
        self._notify = callback
        self._pump = asyncio.create_task(self._print())

    async def write_gatt_char(self, char: str, data: bytes, response: bool = False) -> None:
        assert char == self.WRITE
        assert response
        assert len(data) <= self.mtu_size - 3
        if not self.connected:
            raise OSError("not connected")
        self.writes.append(bytes(data))
        self.typed(bytes(data))

    async def disconnect(self) -> None:
        self.connected = False
        if self._pump is not None:
            self._pump.cancel()
            with suppress(asyncio.CancelledError):
                await self._pump

    def drop(self) -> None:
        """It goes out of reach."""
        self.connected = False
        self._gone(self)

    async def _print(self) -> None:
        while True:
            await asyncio.sleep(0.002)
            while self.connected and self.board.in_waiting:
                self.printed(self.board.read(self.mtu_size - 3 - HEADER.size))

    def notify(self, data: bytes) -> None:
        assert self._notify is not None
        self._notify(None, bytearray(data))

    # -- what differs --------------------------------------------------------------

    def typed(self, data: bytes) -> None:
        self.board.write(data)

    def printed(self, data: bytes) -> None:
        self.notify(data)


class GhostBridge(Nordic):
    """A second GhostESP board that runs ``blebridge``, with the first one on its wire."""

    SERVICE = "47686f73-7445-5350-4272-696467655376"
    WRITE = "0147686f-7374-4553-5042-726964675852"
    NOTIFY = "0247686f-7374-4553-5042-726964675854"

    wired = True
    answers = True

    def __init__(self, board: Board, gone: Callable[[object], None], mtu: int = 64) -> None:
        super().__init__(board, gone, mtu)
        self._number = 0
        self._parts: list[bytes] = []
        self._busy = False

    def _frame(self, kind: int, data: bytes = b"", status: int = 0) -> None:
        self.notify(HEADER.pack(b"GB", 1, kind, status, 0, self._number, len(data)) + data)

    def typed(self, data: bytes) -> None:
        magic, version, kind, _status, flags, number, length = HEADER.unpack(data[:12])
        assert (magic, version, kind) == (b"GB", 1, CMD)
        assert length == len(data) - 12
        first, more = bool(flags & 1), bool(flags & 2)
        assert not flags & ~3
        assert not (first and self._parts)
        assert not (more and not first and not self._parts)
        self._parts.append(data[12:])
        if more:
            return
        command = b"".join(self._parts).strip()
        self._parts = []
        assert 0 < len(command) <= 250
        assert b"\n" not in command
        # The board gets one at a time, and nobody queues for it.
        assert not self._busy, "a command before the one before it was handed over"
        self._number = number
        self._frame(ACK)
        if not self.wired:
            self._frame(ERR, b"comm link down", status=1)
            self._frame(END, status=1)
            return
        self._busy = True
        self.board.write(command + b"\n")
        if self.answers:
            asyncio.get_running_loop().call_later(0.005, self._handed_over)

    def _handed_over(self) -> None:
        self._busy = False
        if self.connected:
            self._frame(END)

    def printed(self, data: bytes) -> None:
        self._frame(DATA, data)
