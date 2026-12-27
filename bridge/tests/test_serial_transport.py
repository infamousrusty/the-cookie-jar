"""Serial transport tests (ADR-0026, workplan PR-05).

A fake port drives the framing, link health, reconnection and write paths with
no hardware and no pyserial, so the logic is covered deterministically. One test at the end
uses pyserial on a pseudo terminal, for what only the real one does.
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import tty
from collections.abc import Sequence

import pytest

from biscuit_bridge.transports.base import Transport, TransportHealth
from biscuit_bridge.transports.serial import (
    DOWN_CLOSED,
    DOWN_OPEN_FAILED,
    SerialTransport,
    TransportClosed,
)


class FakePort:
    def __init__(self, reads: Sequence[bytes | Exception]) -> None:
        self._reads = list(reads)
        self.written: list[bytes] = []
        self.closed = False

    def read(self, size: int) -> bytes:
        if not self._reads:
            return b""
        item = self._reads.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def close(self) -> None:
        self.closed = True


def opener_seq(*ports: FakePort | Exception):
    """A port opener that hands out each port in turn, raising a queued error."""
    it = iter(ports)

    def _open() -> FakePort:
        try:
            nxt = next(it)
        except StopIteration:  # pragma: no cover - a test asked for one too many
            raise OSError("no more ports") from None
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    return _open


async def _collect(transport: SerialTransport, n: int) -> list[str]:
    out: list[str] = []
    agen = transport.lines()
    async for line in agen:
        out.append(line)
        if len(out) >= n:
            break
    await agen.aclose()
    await transport.close()
    return out


async def _collect_all(transport: SerialTransport) -> list[str]:
    return [line async for line in transport.lines()]


# -- lifecycle ---------------------------------------------------------------


def test_open_is_idempotent_then_close(tmp_path) -> None:
    port = FakePort([])
    t = SerialTransport("/dev/x", opener=opener_seq(port))
    asyncio.run(t.open())
    assert t.health().open is True
    asyncio.run(t.open())  # second open is a no-op (opener has only one port)
    asyncio.run(t.close())
    assert port.closed is True
    assert t.health() == TransportHealth(open=False, detail=DOWN_CLOSED, links=1)


def test_open_after_close_raises() -> None:
    t = SerialTransport("/dev/x", opener=opener_seq(FakePort([])))
    asyncio.run(t.close())
    with pytest.raises(TransportClosed):
        asyncio.run(t.open())


def test_open_failure_raises_and_reports() -> None:
    t = SerialTransport("/dev/x", opener=opener_seq(OSError("boom")))
    with pytest.raises(OSError):
        asyncio.run(t.open())
    assert t.health() == TransportHealth(open=False, detail=DOWN_OPEN_FAILED)


def test_close_is_idempotent() -> None:
    port = FakePort([])
    t = SerialTransport("/dev/x", opener=opener_seq(port))
    asyncio.run(t.open())
    asyncio.run(t.close())
    asyncio.run(t.close())  # _port already None: second close is a no-op
    assert port.closed is True


def test_close_swallows_port_error() -> None:
    class BadClose(FakePort):
        def close(self) -> None:
            raise OSError("nope")

    t = SerialTransport("/dev/x", opener=opener_seq(BadClose([])))
    asyncio.run(t.open())
    asyncio.run(t.close())  # best-effort: the error is swallowed
    assert t.health().open is False


# -- writes ------------------------------------------------------------------


def test_write_line_writes_verbatim() -> None:
    port = FakePort([])
    t = SerialTransport("/dev/x", opener=opener_seq(port))
    asyncio.run(t.open())
    asyncio.run(t.write_line(b"scan\n", 1.0))
    assert port.written == [b"scan\n"]


def test_write_without_open_raises() -> None:
    t = SerialTransport("/dev/x", opener=opener_seq(FakePort([])))
    with pytest.raises(TransportClosed):
        asyncio.run(t.write_line(b"x", 1.0))


def test_write_timeout_raises() -> None:
    class SlowPort(FakePort):
        def write(self, data: bytes) -> int:
            time.sleep(0.2)
            return len(data)

    t = SerialTransport("/dev/x", opener=opener_seq(SlowPort([])))
    asyncio.run(t.open())
    with pytest.raises(TimeoutError):
        asyncio.run(t.write_line(b"x", 0.01))


# -- reading and framing -----------------------------------------------------


def test_lines_frames_chunks() -> None:
    port = FakePort([b"AB", b"C\nDEF\n", b"partial"])
    t = SerialTransport("/dev/x", opener=opener_seq(port))
    assert asyncio.run(_collect(t, 2)) == ["ABC", "DEF"]


def test_lines_skips_empty_reads() -> None:
    port = FakePort([b"", b"", b"hi\n"])
    t = SerialTransport("/dev/x", opener=opener_seq(port))
    assert asyncio.run(_collect(t, 1)) == ["hi"]


def test_lines_stops_when_already_closed() -> None:
    t = SerialTransport("/dev/x", opener=opener_seq(FakePort([])))
    asyncio.run(t.close())
    assert asyncio.run(_collect_all(t)) == []


def test_lines_reconnects_after_read_error() -> None:
    p1 = FakePort([b"one\n", OSError("gone")])
    p2 = FakePort([b"two\n"])
    t = SerialTransport("/dev/x", opener=opener_seq(p1, p2))
    assert asyncio.run(_collect(t, 2)) == ["one", "two"]
    assert p1.closed is True  # dropped on the read error before reconnecting


def test_lines_reconnects_after_connect_failure(monkeypatch) -> None:
    slept: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("biscuit_bridge.transports.serial.asyncio.sleep", fake_sleep)
    p = FakePort([b"ok\n"])
    t = SerialTransport("/dev/x", max_backoff=4.0, opener=opener_seq(OSError("x"), OSError("y"), p))
    assert asyncio.run(_collect(t, 1)) == ["ok"]
    assert slept == [0.5, 1.0]  # capped exponential back-off between attempts


def test_lines_breaks_if_closed_during_connect_failure() -> None:
    t = SerialTransport("/dev/x", opener=opener_seq(FakePort([])))

    def opener() -> FakePort:
        t._closed = True  # close arrives while the connect attempt is failing
        raise OSError("boom")

    t._opener = opener
    assert asyncio.run(_collect_all(t)) == []


# -- validation and protocol conformance -------------------------------------


def test_init_validation() -> None:
    with pytest.raises(ValueError):
        SerialTransport("/dev/x", read_size=0)
    with pytest.raises(ValueError):
        SerialTransport("/dev/x", max_backoff=0.1)


def test_satisfies_transport_protocol() -> None:
    t = SerialTransport("/dev/x", opener=opener_seq(FakePort([])))
    assert isinstance(t, Transport)


# -- the default pyserial opener ---------------------------------------------


def test_default_opener_requires_pyserial(monkeypatch) -> None:
    import biscuit_bridge.transports.serial as mod

    monkeypatch.setattr(mod, "_serial", None)
    t = SerialTransport("/dev/ttyUSB0")  # no opener -> the default is built
    with pytest.raises(TransportClosed):
        t._opener()


def test_default_opener_passes_exclusive_and_args(monkeypatch) -> None:
    import biscuit_bridge.transports.serial as mod

    calls: dict[str, object] = {}

    class FakeSerialMod:
        @staticmethod
        def Serial(port, baud, timeout, exclusive):
            calls.update(port=port, baud=baud, timeout=timeout, exclusive=exclusive)
            return FakePort([])

    monkeypatch.setattr(mod, "_serial", FakeSerialMod)
    t = SerialTransport("/dev/ttyUSB0", baud=921600, read_timeout=2.0)
    t._opener()
    assert calls == {
        "port": "/dev/ttyUSB0",
        "baud": 921600,
        "timeout": 2.0,
        "exclusive": True,
    }


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo terminal")
def test_a_short_answer_from_a_real_port_comes_at_once() -> None:
    # pyserial waits for a full buffer or for its time limit, here a minute.
    ours, theirs = os.openpty()
    tty.setraw(theirs)

    async def main() -> list[str]:
        transport = SerialTransport(os.ttyname(theirs), read_timeout=60)
        await transport.open()
        try:
            os.write(ours, b"hello\r\nand more\r\n")
            lines = transport.lines()
            got = [await asyncio.wait_for(anext(lines), 5) for _ in range(2)]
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
