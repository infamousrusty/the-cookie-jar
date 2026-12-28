"""A serial port as a link (ADR-0026). What all links share is in ``test_links.py``.

A stand-in for the port covers most of it. The last test uses pyserial on a pseudo
terminal, for what only the real one does.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import tty

import pytest

from biscuit_bridge.transports import serial as mod
from biscuit_bridge.transports.link import LinkLost
from biscuit_bridge.transports.serial import SerialLink, SerialTransport


class FakePort:
    def __init__(self, waiting: bytes = b"") -> None:
        self.waiting = waiting
        self.asked: list[int] = []
        self.written: list[bytes] = []
        self.closed = False

    @property
    def in_waiting(self) -> int:
        return len(self.waiting)

    def read(self, size: int) -> bytes:
        self.asked.append(size)
        taken, self.waiting = self.waiting[:size], self.waiting[size:]
        return taken

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def close(self) -> None:
        self.closed = True


def test_it_takes_what_is_there_and_asks_for_no_more() -> None:
    port = FakePort(b"hello")
    assert asyncio.run(SerialLink(port).read()) == b"hello"
    assert port.asked == [1, 4]
    assert asyncio.run(SerialLink(FakePort(b"h")).read()) == b"h"
    assert asyncio.run(SerialLink(FakePort()).read()) == b""


def test_a_port_is_not_closed_under_a_read() -> None:
    reading, go = threading.Event(), threading.Event()

    class Slow(FakePort):
        def read(self, size: int) -> bytes:
            reading.set()
            go.wait(5)
            assert not self.closed
            return b""

    async def main() -> None:
        port = Slow()
        link = SerialLink(port)
        read = asyncio.create_task(link.read())
        await asyncio.to_thread(reading.wait, 5)
        closing = asyncio.create_task(link.close())
        await asyncio.sleep(0.02)
        assert not port.closed
        go.set()
        await asyncio.gather(read, closing)
        assert port.closed

    asyncio.run(main())


def test_the_transport_drives_the_port() -> None:
    async def main() -> None:
        port = FakePort(b"one\ntwo\n")
        transport = SerialTransport("unused", opener=lambda: port)
        await transport.open()
        await transport.write_line(b"scan\n", 1)
        lines = transport.lines()
        assert [await anext(lines), await anext(lines)] == ["one", "two"]
        await transport.close()
        assert (port.written, port.closed) == ([b"scan\n"], True)

    asyncio.run(main())


def test_without_pyserial_it_says_so(monkeypatch) -> None:
    monkeypatch.setattr(mod, "_serial", None)
    with pytest.raises(LinkLost, match="pyserial"):
        asyncio.run(SerialTransport("/dev/ttyUSB0").open())


def test_the_port_is_opened_for_this_program_alone(monkeypatch) -> None:
    calls: list[tuple[tuple, dict]] = []

    class FakeModule:
        @staticmethod
        def Serial(*args, **kwargs):
            calls.append((args, kwargs))
            return FakePort()

    monkeypatch.setattr(mod, "_serial", FakeModule)
    asyncio.run(SerialTransport("/dev/ttyUSB0", baud=921600).open())
    assert calls == [
        (("/dev/ttyUSB0", 921600), {"timeout": 1.0, "write_timeout": 5.0, "exclusive": True})
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo terminal")
def test_a_short_answer_from_a_real_port_comes_at_once(monkeypatch) -> None:
    # pyserial waits for a full buffer or for its time limit, here three seconds.
    monkeypatch.setattr(mod, "IDLE_S", 3)
    ours, theirs = os.openpty()
    tty.setraw(theirs)

    async def main() -> list[str]:
        transport = SerialTransport(os.ttyname(theirs))
        await transport.open()
        try:
            os.write(ours, b"hello\r\nand more\r\n")
            lines = transport.lines()
            got = [await asyncio.wait_for(anext(lines), 2) for _ in range(2)]
            await transport.write_line(b"who\n", 5)
            assert os.read(ours, 16) == b"who\n"
            return got
        finally:
            await transport.close()

    try:
        assert asyncio.run(main()) == ["hello", "and more"]
    finally:
        os.close(ours)
        os.close(theirs)
