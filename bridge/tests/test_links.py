"""The link layer: whatever a link is made of, the transport on top behaves the same."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable

import pytest

from biscuit_bridge.preflight import AddressNotAllowed
from biscuit_bridge.transports import link as mod
from biscuit_bridge.transports.base import Transport, TransportHealth
from biscuit_bridge.transports.lines import LineTransport
from biscuit_bridge.transports.link import HungUp, LinkLost, tcp_link

ADDRESS = "AA:BB:CC:DD:EE:FF"


class Pipe:
    """A link that gives what it was told to, and then nothing."""

    def __init__(self, *reads: bytes | Exception) -> None:
        self.reads = list(reads)
        self.written: list[bytes] = []
        self.closed = 0
        self.on_write: Callable[[], object] | None = None

    async def read(self) -> bytes:
        await asyncio.sleep(0)
        if not self.reads:
            return b""
        item = self.reads.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def write(self, data: bytes) -> None:
        if self.on_write is not None:
            result = self.on_write()
            if asyncio.iscoroutine(result):
                await result
        self.written.append(data)

    async def close(self) -> None:
        self.closed += 1


def opening(*links: Pipe | Exception):
    """An opener that hands out one after the other."""
    left = list(links)

    async def _open() -> Pipe:
        item = left.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return _open


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    """The waits between two tries, none of which is waited for."""
    seen: list[float] = []

    async def wait(self, seconds: float) -> None:
        if not self._closed:
            seen.append(seconds)

    monkeypatch.setattr(mod.KeptLink, "_wait", wait)
    return seen


async def take(transport: LineTransport, count: int) -> list[str]:
    lines = transport.lines()
    try:
        return [await asyncio.wait_for(anext(lines), 5) for _ in range(count)]
    finally:
        await lines.aclose()
        await transport.close()


def test_it_is_a_transport() -> None:
    assert isinstance(LineTransport(opening(), name="x"), Transport)


def test_it_opens_once_and_closes_for_good() -> None:
    async def main() -> None:
        pipe = Pipe()
        transport = LineTransport(opening(pipe), name="x")
        assert transport.health() == TransportHealth(False)
        await asyncio.gather(transport.open(), transport.open())
        assert transport.health() == TransportHealth(True, "", 1)
        await transport.close()
        await transport.close()
        assert pipe.closed == 1
        assert transport.health() == TransportHealth(False, mod.DOWN_CLOSED, 1)
        with pytest.raises(LinkLost):
            await transport.open()
        assert [line async for line in transport.lines()] == []

    asyncio.run(main())


def test_a_link_that_does_not_open_says_so_once_and_names_nobody(caplog) -> None:
    async def main() -> None:
        failure = OSError(f"cannot reach {ADDRESS}")
        transport = LineTransport(opening(failure, failure), name="board")
        for _ in range(2):
            with pytest.raises(OSError, match="cannot reach"):
                await transport.open()
        assert transport.health() == TransportHealth(False, mod.DOWN_OPEN_FAILED)

    with caplog.at_level(logging.WARNING):
        asyncio.run(main())
    assert [r.getMessage() for r in caplog.records] == ["board: open failed (OSError)"]


def test_a_link_that_opens_after_the_transport_was_closed_is_closed_too() -> None:
    async def main() -> None:
        pipe, go = Pipe(), asyncio.Event()

        async def slow() -> Pipe:
            await go.wait()
            return pipe

        transport = LineTransport(slow, name="x")
        opened = asyncio.create_task(transport.open())
        await asyncio.sleep(0)
        await transport.close()
        go.set()
        with pytest.raises(LinkLost):
            await opened
        assert pipe.closed == 1

    asyncio.run(main())


def test_lines_come_whole_however_they_were_cut() -> None:
    pipe = Pipe(b"AB", b"", b"C\r\nDEF\n", b"half")
    assert asyncio.run(take(LineTransport(opening(pipe), name="x"), 2)) == ["ABC", "DEF"]


def test_it_comes_back_and_joins_nothing_across_the_gap(waits) -> None:
    first, second = Pipe(b"one\nha", OSError(ADDRESS)), Pipe(b"lf\ntwo\n")

    async def main() -> None:
        transport = LineTransport(opening(first, OSError(), OSError(), second), name="x")
        lines = transport.lines()
        assert [await anext(lines) for _ in range(3)] == ["one", "lf", "two"]
        assert transport.health() == TransportHealth(True, "", 2)
        await transport.close()

    asyncio.run(main())
    assert first.closed == 1
    assert waits == [0.5, 1.0, 2.0]


def test_the_wait_grows_to_its_limit_and_no_further(waits) -> None:
    failures = [OSError()] * 5
    transport = LineTransport(opening(*failures, Pipe(b"a\n")), name="x", max_backoff=2.0)
    assert asyncio.run(take(transport, 1)) == ["a"]
    assert waits == [0.5, 1.0, 2.0, 2.0, 2.0]
    with pytest.raises(ValueError, match="max_backoff"):
        LineTransport(opening(), name="x", max_backoff=0.1)


def test_a_link_that_lasted_starts_with_a_short_wait_again(waits, monkeypatch) -> None:
    monkeypatch.setattr(mod, "SOUND_AFTER_S", 0.0)
    lost = [Pipe(OSError()) for _ in range(3)]
    asyncio.run(take(LineTransport(opening(*lost, Pipe(b"a\n")), name="x"), 1))
    assert waits == [0.5, 0.5, 0.5]


def test_it_gives_way_to_somebody_else(waits) -> None:
    transport = LineTransport(opening(Pipe(HungUp()), Pipe(b"a\n")), name="x")
    assert asyncio.run(take(transport, 1)) == ["a"]
    assert waits == [mod.GIVE_WAY_S]


def test_whoever_wants_it_back_at_once_can_say_so() -> None:
    async def main() -> None:
        transport = LineTransport(opening(Pipe(HungUp()), Pipe(b"a\n")), name="x")
        lines = transport.lines()
        coming = asyncio.ensure_future(anext(lines))
        while transport.health().detail != mod.DOWN_HUNG_UP:
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        transport.retry_now()
        assert await asyncio.wait_for(coming, 2) == "a"
        await transport.close()

    asyncio.run(main())


def test_closing_ends_a_wait() -> None:
    async def main() -> None:
        transport = LineTransport(opening(Pipe(HungUp())), name="x")
        lines = transport.lines()
        coming = asyncio.ensure_future(anext(lines, None))
        await asyncio.sleep(0.02)
        await transport.close()
        assert await asyncio.wait_for(coming, 2) is None

    asyncio.run(main())


def test_a_write_needs_a_link() -> None:
    with pytest.raises(LinkLost):
        asyncio.run(LineTransport(opening(), name="x").write_line(b"a\n", 1))


def test_writes_go_one_after_the_other() -> None:
    async def main() -> None:
        pipe, busy = Pipe(), 0

        async def slow() -> None:
            nonlocal busy
            busy += 1
            assert busy == 1
            await asyncio.sleep(0.01)
            busy -= 1

        pipe.on_write = slow
        transport = LineTransport(opening(pipe), name="x")
        await transport.open()
        await asyncio.gather(*(transport.write_line(b"%d\n" % i, 5) for i in range(3)))
        assert pipe.written == [b"0\n", b"1\n", b"2\n"]
        await transport.close()

    asyncio.run(main())


def test_a_write_that_does_not_finish_ends_the_link() -> None:
    async def main() -> None:
        stuck = Pipe()
        stuck.on_write = asyncio.Event().wait
        transport = LineTransport(opening(stuck), name="x")
        await transport.open()
        with pytest.raises(TimeoutError):
            await transport.write_line(b"a\n", 0.01)
        assert stuck.closed == 1
        assert transport.health() == TransportHealth(False, mod.DOWN_WRITE_FAILED, 1)

    asyncio.run(main())


def test_a_link_that_cannot_be_closed_is_given_up_all_the_same() -> None:
    class Stubborn(Pipe):
        async def close(self) -> None:
            raise OSError("no")

    async def main() -> None:
        transport = LineTransport(opening(Stubborn()), name="x")
        await transport.open()
        await transport.close()
        assert not transport.health().open

    asyncio.run(main())


# -- over the network ----------------------------------------------------------


def test_lines_over_tcp_both_ways_until_the_other_side_hangs_up() -> None:
    async def main() -> None:
        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(b"you said: " + await reader.readline())
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            transport = LineTransport(tcp_link("127.0.0.1", port), name="x")
            await transport.open()
            await transport.write_line(b"hello\n", 5)
            lines = transport.lines()
            assert await asyncio.wait_for(anext(lines), 5) == "you said: hello"
            reading = asyncio.ensure_future(anext(lines, None))
            async with asyncio.timeout(5):
                while transport.health().detail != mod.DOWN_HUNG_UP:
                    await asyncio.sleep(0.01)
            await transport.close()
            assert await reading is None

    asyncio.run(main())


def test_a_quiet_connection_is_not_a_lost_one() -> None:
    async def main() -> None:
        reader = asyncio.StreamReader()
        with contextlib.suppress(TimeoutError):
            assert await mod.TcpLink(reader, None, idle=0.01).read() == b""  # type: ignore[arg-type]

    asyncio.run(main())


def test_nothing_is_sent_beyond_the_local_network() -> None:
    with pytest.raises(AddressNotAllowed):
        asyncio.run(tcp_link("8.8.8.8", 4403)())
