"""The part that all stand-ins share: a serial port with something at the other end."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from contextlib import suppress

from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import Adapter
from biscuit_bridge.platform.bus import EventBus
from biscuit_bridge.platform.envelope import Envelope
from biscuit_bridge.platform.session import Phase, Session
from biscuit_bridge.transports.serial import SerialTransport


class Board:
    """What a firmware does with a line. Subclasses answer in :meth:`command`."""

    echo = ""

    def __init__(self) -> None:
        self.received: list[str] = []
        self.present = True
        self._typed = b""
        self._printed = bytearray()
        self._some = threading.Condition()

    # -- for the firmware --------------------------------------------------------

    def command(self, line: str) -> None:
        raise NotImplementedError

    def print(self, text: str, end: str = "\r\n") -> None:
        with self._some:
            self._printed += (text + end).encode("utf-8", "surrogateescape")
            self._some.notify_all()

    def restart(self) -> None:
        """Whatever a firmware forgets when it loses power."""
        self._typed = b""

    # -- for the test ------------------------------------------------------------

    def unplug(self) -> None:
        with self._some:
            self.present = False
            self._printed.clear()
            self._some.notify_all()

    def plug_in(self) -> None:
        self.restart()
        self.present = True

    # -- pyserial's side ---------------------------------------------------------

    def open(self) -> Board:
        if not self.present:
            raise OSError("no such device")
        return self

    @property
    def in_waiting(self) -> int:
        with self._some:
            return min(len(self._printed), 47)

    def read(self, size: int) -> bytes:
        with self._some:
            self._some.wait_for(lambda: self._printed or not self.present, timeout=0.02)
            if not self.present:
                raise OSError("device disconnected")
            # In small pieces, as they come over a cable.
            taken = bytes(self._printed[: min(size, 48)])
            del self._printed[: len(taken)]
            return taken

    def write(self, data: bytes) -> int:
        if not self.present:
            raise OSError("device disconnected")
        *lines, self._typed = (self._typed + data).split(b"\n")
        for raw in lines:
            line = raw.decode().strip()
            if line:
                self.received.append(line)
                self.command(line)
        return len(data)

    def close(self) -> None:
        pass


class Bench:
    """A session with a board on it, and what it published."""

    def __init__(self, session: Session, board: Board, bus: EventBus) -> None:
        self.session = session
        self.board = board
        self.events: list[Envelope] = []
        self._sink = bus.subscribe("bench", maxsize=10_000)

    def of(self, kind: str) -> list[dict]:
        while not self._sink.queue.empty():
            self.events.append(self._sink.queue.get_nowait())
        return [dict(event.payload or {}) for event in self.events if event.type == kind]

    async def until(self, seen: Callable[[], object], what: str = "") -> None:
        for _ in range(500):
            if seen():
                return
            await asyncio.sleep(0.01)
        raise AssertionError(
            f"did not happen: {what or seen}; {self.session.phase}, {self.board.received},"
            f" {self.of('status')}, {self.of('error')}"
        )

    async def ready(self) -> None:
        await self.until(lambda: self.session.phase is Phase.READY, "the device is ready")


def on_the_bench(
    adapter: Adapter, board: Board, check: Callable[[Bench], Awaitable[None]], **options: float
) -> None:
    """Run ``check`` while a session drives ``board`` through the serial transport."""

    async def main() -> None:
        bus = EventBus()
        session = Session(
            device_id=ids.new_device_id(),
            adapter=adapter,
            transport=SerialTransport("unused", opener=board.open),
            bus=bus,
            tick=0.01,
            **options,
        )
        bench = Bench(session, board, bus)
        running = asyncio.create_task(session.run())
        try:
            await asyncio.wait_for(check(bench), 20)
        finally:
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running

    asyncio.run(main())
