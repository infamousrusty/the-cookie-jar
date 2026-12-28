"""The guard between a board and the app: real sockets on both sides, no board and no app."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web

HERE = Path(__file__).resolve().parents[2] / "package/serial/usr/lib/cookie-jar-serial"
sys.path.insert(0, str(HERE))

import allow  # noqa: E402
import boards  # noqa: E402
import guard  # noqa: E402
import stream  # noqa: E402
from boards import Board  # noqa: E402
from lines import is_stop, may_send  # noqa: E402

ONE, TWO = "1" * 16, "2" * 16


class Device:
    """What ser2net offers: one connection at a time, and a word for the second one."""

    def __init__(self, folder: Path, tty: str) -> None:
        self.path = folder / tty / "socket"
        self.path.parent.mkdir()
        self.heard = b""
        self.connections = 0
        self.stuck = False
        #: So many connections end as soon as something arrives, and it is lost.
        self.drops = 0
        self._writer: asyncio.StreamWriter | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_unix_server(self._serve, self.path)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._writer:
            writer.write(b"Port already in use\r\n")
            writer.close()
            return
        self.connections += 1
        if self.drops:
            self.drops -= 1
            await reader.read(4096)
            writer.close()
            return
        self._writer = writer
        with contextlib.suppress(OSError):
            while not self.stuck and (data := await reader.read(4096)):
                self.heard += data
            while self.stuck:  # what has arrived until then is lost
                await asyncio.sleep(0.01)
        self._writer = None
        writer.close()

    async def says(self, data: bytes) -> None:
        assert self._writer
        self._writer.write(data)
        await self._writer.drain()

    def unplug(self) -> None:
        self._server.close()
        assert self._writer
        self._writer.close()
        self.path.unlink(missing_ok=True)


class App:
    """The end of the connection that the app holds."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "uplink"
        self._connected: asyncio.Queue[web.WebSocketResponse] = asyncio.Queue()
        self._request = 0
        self.said: dict[int, list[tuple[int, bytes]]] = {}
        self.told: list[dict[str, Any]] = []
        self.streams: list[int] = []

    async def start(self) -> None:
        application = web.Application()
        application.router.add_get("/node/serial", self._serve)
        self.runner = web.AppRunner(application, shutdown_timeout=0.1)
        await self.runner.setup()
        await web.UnixSite(self.runner, str(self.path)).start()

    async def _serve(self, request: web.Request) -> web.WebSocketResponse:
        self.socket = web.WebSocketResponse()
        await self.socket.prepare(request)
        await self._connected.put(self.socket)
        async for message in self.socket:
            if message.type is aiohttp.WSMsgType.BINARY:
                number, at = guard.SAID.unpack_from(message.data)
                self.said.setdefault(number, []).append((at, message.data[guard.SAID.size :]))
            else:
                self.told.append(json.loads(message.data))
        return self.socket

    async def connected(self) -> None:
        async with asyncio.timeout(10):
            await self._connected.get()

    async def answer(self, **wanted: Any) -> dict[str, Any]:
        """The first message with these values that nobody has asked for yet."""

        def find() -> dict[str, Any] | None:
            for message in self.told:
                if wanted.items() <= message.items():
                    self.told.remove(message)
                    return message
            return None

        return await until(find)

    async def asks(self, **message: Any) -> dict[str, Any]:
        self._request += 1
        await self.socket.send_str(json.dumps({"request": self._request, **message}))
        if message["type"] == "close":
            return await self.answer(type="closed")
        return await self.answer(request=self._request)

    async def opens(self, device: str = ONE, mode: str = "commands", **more: Any) -> int:
        answer = await self.asks(type="open", device=device, mode=mode, **more)
        assert answer["type"] == "opened", answer
        self.streams.append(int(answer["stream"]))
        return self.streams[-1]

    async def tells(self, number: int, data: bytes) -> str:
        self._request += 1
        await self.socket.send_bytes(guard.TOLD.pack(number, self._request) + data)
        answer = await self.answer(request=self._request)
        return str(answer.get("why", answer["type"]))

    def text(self, number: int) -> bytes:
        """What a device said, after a check that nothing is missing or twice."""
        whole = b""
        for at, data in self.said.get(number, []):
            assert at == len(whole)
            whole += data
        return whole


async def until[T](find: Callable[[], T | None], seconds: float = 8) -> T:
    async with asyncio.timeout(seconds):
        while not (found := find()):
            await asyncio.sleep(0.01)
    return found


class World:
    def __init__(self, folder: Path) -> None:
        self.app = App(folder)
        (folder / "owed").mkdir()
        self.owed = guard.Owed(folder / "owed")
        self.devices = {ONE: Device(folder, "ttyUSB0"), TWO: Device(folder, "ttyACM0")}
        self.unlocked: dict[str, float] = {}

    def start_guard(self) -> None:
        it = guard.Guard(self.look, lambda board: self.unlocked.get(board, 0), self.owed)
        self.running = asyncio.create_task(it.run(self.app.path))

    async def stop_guard(self) -> None:
        self.running.cancel()
        await asyncio.wait([self.running])
        assert self.running.cancelled()  # and nothing went wrong on the way

    def look(self) -> dict[str, Board]:
        return {
            name: FakeBoard(name, device.path.parent.name, "303a", "1001", "Board", True, device)
            for name, device in self.devices.items()
            if device.path.exists()
        }


class FakeBoard(Board):
    """A board whose socket lies in the folder of the test."""

    def __init__(self, *about: Any) -> None:
        super().__init__(*about[:-1])
        object.__setattr__(self, "_at", about[-1].path)

    __slots__ = ("_at",)

    @property
    def socket(self) -> Path:
        return self._at  # type: ignore[attr-defined,no-any-return]


@asynccontextmanager
async def world() -> AsyncIterator[World]:
    # Not pytest's folder: the path of a Unix socket has to be short.
    with tempfile.TemporaryDirectory(prefix="cj") as name:
        it = World(Path(name))
        for device in it.devices.values():
            await device.start()
        await it.app.start()
        it.start_guard()
        await it.app.connected()
        try:
            yield it
            assert not it.running.done()
        finally:
            await it.stop_guard()
            await it.app.runner.cleanup()


def in_world(test: Callable[[World], Awaitable[None]]) -> Callable[[], None]:
    def run() -> None:
        async def inside() -> None:
            async with asyncio.timeout(30), world() as it:
                await test(it)

        asyncio.run(inside())

    run.__name__, run.__doc__ = test.__name__, test.__doc__
    return run


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "LOOK_EVERY_S", 0.05)
    monkeypatch.setattr(guard, "TRY_AGAIN_S", 0.05)
    monkeypatch.setattr(stream, "BUSY_WITHIN_S", 0.05)
    monkeypatch.setattr(stream, "LINGER_S", 0.02)


# The list


@pytest.mark.parametrize(
    "data", [b"stopscan\n", b"scanall\r\n", b"\n", b"channel 11\nreceive\n", b"sniffbt -t flock\n"]
)
def test_lines_that_may_be_sent(data: bytes) -> None:
    assert may_send(data)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"scanall",  # half a line
        b"stop\nattack",
        b"attack -t deauth\n",
        b"scanall\nattack -t deauth\n",
        b"scanall\rattack -t deauth\n",
        b"scanall;attack\n",
        b" scanall\n",
        b"scanall \n",
        b"SCANALL\n",
        b"scanall\x00\n",
        b"scanall\x1b[A\n",
        "detail_ssid \u0661\n".encode(),  # a digit, but not one of ours
        b"sniffbt -t flipper -x\n",
        b"evilportal -c start\n",
        b"reboot\n",
    ],
)
def test_lines_that_may_not(data: bytes) -> None:
    assert not may_send(data)


def test_every_ending_is_a_stop() -> None:
    assert may_send(stream.ENDINGS) and stream.ENDINGS.startswith(b"\n")
    assert all(is_stop(line) for line in stream.ENDINGS.decode().split())
    assert not is_stop("scanall")


# Between the app and a board


@in_world
async def test_the_app_learns_what_is_plugged_in(it: World) -> None:
    first = await it.app.answer(type="devices")
    assert first["version"] == 1 and [d["id"] for d in first["devices"]] == [ONE, TWO]
    assert "serial" not in first["devices"][0]
    it.unlocked[TWO] = 60
    again = await it.app.answer(type="devices")
    assert [d["unlocked"] for d in again["devices"]] == [False, True]


@in_world
async def test_a_scan(it: World) -> None:
    number = await it.app.opens()
    assert await it.app.tells(number, b"scanall\n") == "written"
    device = it.devices[ONE]
    await until(lambda: device.heard == b"scanall\n")
    await device.says(b"one\n")
    await device.says(bytes(range(256)))
    await until(lambda: it.app.text(number) == b"one\n" + bytes(range(256)))
    await it.app.asks(type="close", stream=number)
    assert await it.app.tells(number, b"scanall\n") == "not_there"


@in_world
async def test_what_a_mode_allows(it: World) -> None:
    listening = await it.app.opens(mode="listen")
    assert await it.app.tells(listening, b"stop\n") == "only_listening"
    commands = await it.app.opens(TWO)
    assert await it.app.tells(commands, b"attack -t deauth\n") == "not_on_the_list"
    assert it.devices[ONE].heard == it.devices[TWO].heard == b""


# What was unlocked ends with the unlock

ATTACK = b"attack -t deauth\n"
ENDED = b"\nstop\nstopscan\n"


@in_world
async def test_full_needs_somebody_at_the_gateway(it: World) -> None:
    answer = await it.app.asks(type="open", device=ONE, mode="full")
    assert answer["why"] == "not_unlocked"
    it.unlocked[ONE] = 60
    number = await it.app.opens(mode="full")
    assert await it.app.tells(number, b"attack") == "written"

    del it.unlocked[ONE]
    # At once, not only when the guard looks the next time.
    assert await it.app.tells(number, b" -t deauth\n") == "not_unlocked"
    assert (await it.app.answer(type="closed"))["why"] == "unlock_over"
    # The half line is ended before anything else can complete it, and then stopped.
    await until(lambda: it.devices[ONE].heard == b"attack" + ENDED)
    await until(lambda: ONE not in it.owed)
    commands = await it.app.opens()
    assert await it.app.tells(commands, b"\n") == "written"


async def _ends(it: World) -> None:
    del it.unlocked[ONE]


async def _closes(it: World) -> None:
    await it.app.asks(type="close", stream=next(iter(it.app.streams)))


async def _loses_ser2net(it: World) -> None:
    """It comes back after the unlock has run out."""
    it.devices[ONE].unplug()
    del it.unlocked[ONE]
    await it.app.answer(type="closed")
    await it.devices[ONE].start()


async def _stops(it: World) -> None:
    await it.stop_guard()
    assert it.devices[ONE].heard.endswith(ATTACK + ENDED)
    it.start_guard()


async def _loses_the_first_stops(it: World) -> None:
    """ser2net takes them and ends before the board has them."""
    it.devices[ONE].drops = 2
    del it.unlocked[ONE]


async def _is_killed(it: World) -> None:
    """What a kill leaves: the device is free again, and nobody has told it anything."""
    await it.stop_guard()
    it.devices[ONE].heard = ATTACK
    it.owed.add(ONE)
    del it.unlocked[ONE]
    it.start_guard()


async def _does_not_listen(it: World) -> None:
    """Nothing gets through, not even the first stop. Later it listens again."""
    device = it.devices[ONE]
    device.stuck = True
    for _ in range(8):
        await it.app.tells(next(iter(it.app.streams)), b"x" * 500)
    del it.unlocked[ONE]
    await asyncio.sleep(0.5)
    assert ENDED not in device.heard and ONE in it.owed
    device.stuck = False


@pytest.mark.parametrize(
    "happens",
    [
        _ends,
        _closes,
        _loses_ser2net,
        _loses_the_first_stops,
        _stops,
        _is_killed,
        _does_not_listen,
    ],
)
def test_no_attack_outlives(happens: Callable[[World], Awaitable[None]]) -> None:
    @in_world
    async def run(it: World) -> None:
        it.unlocked[ONE] = 60
        number = await it.app.opens(mode="full")
        assert await it.app.tells(number, ATTACK) == "written"
        await until(lambda: it.devices[ONE].heard == ATTACK)
        assert ONE in it.owed
        await happens(it)
        await until(lambda: it.devices[ONE].heard.endswith(ENDED), 12)
        await until(lambda: ONE not in it.owed)

    run()


@in_world
async def test_nothing_else_before_the_stop(it: World) -> None:
    it.unlocked[ONE] = 60
    number = await it.app.opens(mode="full")
    await it.app.tells(number, b"attack -t deauth")
    it.devices[ONE].stuck = True
    del it.unlocked[ONE]
    await it.app.answer(type="closed")
    for mode in ("listen", "commands"):
        answer = await it.app.asks(type="open", device=ONE, mode=mode)
        assert answer["why"] == "stopping"
    it.devices[ONE].stuck = False


@in_world
async def test_trust_that_is_taken_back(it: World) -> None:
    it.unlocked[ONE] = float("inf")
    number = await it.app.opens(mode="full")
    await it.app.tells(number, ATTACK)
    await it.app.asks(type="close", stream=number)
    await asyncio.sleep(0.2)
    assert it.devices[ONE].heard == ATTACK
    del it.unlocked[ONE]
    await until(lambda: it.devices[ONE].heard == ATTACK + ENDED)


@in_world
async def test_one_stuck_device_does_not_hold_up_another(it: World) -> None:
    it.unlocked |= {ONE: 60, TWO: 60}
    for device in (ONE, TWO):
        await it.app.tells(await it.app.opens(device, mode="full"), ATTACK)
    it.devices[ONE].stuck = True
    it.unlocked.clear()
    await until(lambda: it.devices[TWO].heard == ATTACK + ENDED, 2)
    it.devices[ONE].stuck = False


def test_an_app_that_does_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """It holds up nothing: the unlock ends, the scan ends, and a new connection works."""
    monkeypatch.setattr(guard, "SEND_TIMEOUT_S", 0.3)
    monkeypatch.setattr(guard, "AWAY_S", 0.3)

    @in_world
    async def run(it: World) -> None:
        it.unlocked[ONE] = 60
        await it.app.tells(await it.app.opens(mode="full"), ATTACK)
        await it.app.tells(await it.app.opens(TWO, stops=["stopscan"]), b"scanall\n")
        assert it.app.socket._req and it.app.socket._req.transport
        it.app.socket._req.transport.pause_reading()
        for _ in range(600):
            await it.devices[TWO].says(b"x" * 1000)
        del it.unlocked[ONE]
        await until(lambda: it.devices[ONE].heard == ATTACK + ENDED, 2)
        await until(lambda: it.devices[TWO].heard == b"scanall\nstopscan\n")
        await it.app.connected()

    run()


@in_world
async def test_a_trusted_radio_is_sent_nothing_of_ours(it: World) -> None:
    it.unlocked[ONE] = float("inf")
    number = await it.app.opens(mode="full")
    assert await it.app.tells(number, b"\x94\xc3\x00\x01\xff") == "written"
    await it.app.asks(type="close", stream=number)
    assert it.devices[ONE].heard == b"\x94\xc3\x00\x01\xff"


@in_world
async def test_one_holder_for_each_device(it: World) -> None:
    number = await it.app.opens()
    assert (await it.app.asks(type="open", device=ONE, mode="listen"))["why"] == "in_use"
    await it.app.asks(type="close", stream=number)
    await it.app.opens(mode="listen")


@in_world
async def test_closing_stops_the_scan(it: World) -> None:
    number = await it.app.opens(stops=["stopscan"])
    await it.app.tells(number, b"scanall\n")
    await it.app.asks(type="close", stream=number)
    assert it.devices[ONE].heard == b"scanall\nstopscan\n"
    refused = await it.app.asks(type="open", device=ONE, mode="commands", stops=["scanall"])
    assert refused["why"] == "not_a_stop"


@in_world
async def test_too_fast(it: World) -> None:
    number = await it.app.opens()
    answers = [await it.app.tells(number, b"scanall\n" * 200) for _ in range(6)]
    assert answers[0] == "written" and answers[-1] == "too_fast"


@in_world
async def test_unplugged(it: World) -> None:
    number = await it.app.opens()
    await it.devices[ONE].says(b"the last words")
    it.devices[ONE].unplug()
    assert await it.app.answer(type="closed") == {
        "type": "closed", "stream": number, "why": "unplugged",
    }  # fmt: skip
    assert it.app.text(number) == b"the last words"
    assert (await it.app.asks(type="open", device=ONE, mode="listen"))["why"] == "not_there"


@in_world
async def test_a_short_loss_of_the_connection_loses_nothing(it: World) -> None:
    number = await it.app.opens()
    await it.devices[ONE].says(b"before ")
    await until(lambda: it.app.text(number) == b"before ")
    await it.app.socket.close()
    await it.app.connected()
    await it.devices[ONE].says(b"while away ")
    # The last bytes were lost on the way, so the app asks for them again.
    it.app.said[number] = [(0, b"bef")]
    request = {"type": "open", "device": ONE, "mode": "commands", "stream": number, "next": 3}
    for wrong in ({"device": TWO}, {"mode": "listen"}):
        assert (await it.app.asks(**request | wrong))["why"] == "not_there"
    again = await it.app.asks(**request)
    assert again["stream"] == number and again["next"] == 3
    await until(lambda: it.app.text(number) == b"before while away ")
    assert (await it.app.asks(**request))["why"] == "not_there"  # it is in use now
    assert it.devices[ONE].connections == 1


def test_a_stream_that_the_app_has_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    """It is there again, but does not ask for the stream."""
    monkeypatch.setattr(guard, "AWAY_S", 0.3)

    @in_world
    async def run(it: World) -> None:
        number = await it.app.opens(stops=["stopscan"])
        await it.app.tells(number, b"scanall\n")
        await it.app.socket.close()
        await it.app.connected()
        await until(lambda: it.devices[ONE].heard == b"scanall\nstopscan\n")

    run()


def test_away_for_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "AWAY_S", 0.2)

    @in_world
    async def run(it: World) -> None:
        number = await it.app.opens(stops=["stopscan"])
        await it.app.tells(number, b"scanall\n")
        await it.app.runner.cleanup()
        await until(lambda: it.devices[ONE].heard == b"scanall\nstopscan\n")

    run()


@in_world
async def test_what_does_not_fit_is_missing_in_the_numbers(it: World) -> None:
    number = await it.app.opens(mode="listen")
    await it.app.socket.close()
    await it.app.connected()
    size = stream.KEPT // 1000 * 1000 + 100_000
    for _ in range(size // 1000):
        await it.devices[ONE].says(b"x" * 1000)
    await asyncio.sleep(0.2)
    again = await it.app.asks(type="open", device=ONE, mode="listen", stream=number, next=0)
    assert 0 < again["next"] <= 100_000 + stream.READ_SIZE
    said = it.app.said.setdefault(number, [])
    await until(lambda: said and said[-1][0] + len(said[-1][1]) == size)
    assert said[0][0] == again["next"]
    assert sum(len(data) for _, data in said) == size - again["next"]


@pytest.mark.parametrize(
    "message",
    [
        "[]",
        "{",
        '{"type":"open"}',
        '{"request":true,"type":"close","stream":1}',
        '{"request":1,"type":"shell"}',
        '{"request":1,"type":"open","device":"../x","mode":"listen"}',
        '{"request":1,"type":"open","device":"1111111111111111","mode":"all"}',
        '{"request":1,"type":"open","device":"1111111111111111","mode":"listen","stops":"stop"}',
        b"\x00\x01",
    ],
)
def test_what_cannot_be_read_ends_the_connection(message: str | bytes) -> None:
    @in_world
    async def run(it: World) -> None:
        if isinstance(message, bytes):
            await it.app.socket.send_bytes(message)
        else:
            await it.app.socket.send_str(message)
        await until(lambda: it.app.socket.closed)
        await it.app.connected()  # and then it comes back

    run()


@in_world
async def test_listening_never_sends_anything(it: World) -> None:
    number = await it.app.opens(mode="listen", stops=["stop"])
    await it.app.asks(type="close", stream=number)
    assert it.devices[ONE].heard == b""


@in_world
async def test_a_device_that_ser2net_still_holds_for_somebody_else(it: World) -> None:
    _, other = await asyncio.open_unix_connection(it.devices[ONE].path)
    await until(lambda: it.devices[ONE].connections)
    asyncio.get_running_loop().call_later(0.4, other.close)
    number = await it.app.opens()
    await it.devices[ONE].says(b"mine")
    await until(lambda: it.app.text(number) == b"mine")


def test_not_more_devices_than_it_can_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "MOST_STREAMS", 1)

    @in_world
    async def run(it: World) -> None:
        await it.app.opens()
        answer = await it.app.asks(type="open", device=TWO, mode="listen")
        assert answer["why"] == "too_many"

    run()


def test_an_app_that_falls_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    """The connection stands, but nobody is there: the scan does not go on for good."""
    monkeypatch.setattr(guard, "HEARTBEAT_S", 0.2)
    monkeypatch.setattr(guard, "AWAY_S", 0.2)

    @in_world
    async def run(it: World) -> None:
        await it.app.tells(await it.app.opens(stops=["stopscan"]), b"scanall\n")
        assert it.app.socket._req and it.app.socket._req.transport
        it.app.socket._req.transport.pause_reading()
        await until(lambda: it.devices[ONE].heard == b"scanall\nstopscan\n", 3)

    run()


def test_a_device_that_takes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stream ends: the next line must not complete what is out already."""
    monkeypatch.setattr(stream, "WRITE_TIMEOUT_S", 0.2)
    monkeypatch.setattr(stream, "BYTES_PER_S", 1_000_000)

    @in_world
    async def run(it: World) -> None:
        number = await it.app.opens()
        it.devices[ONE].stuck = True

        async def written() -> bool:
            return await it.app.tells(number, b"scanall\n" * 400) == "written"

        while await written():
            pass
        assert (await it.app.answer(type="closed"))["why"] == "write_failed"
        it.devices[ONE].stuck = False

    run()


# What is plugged in


def plug(
    system: Path, tty: str, *, serial: str = "", port: str = "1-1.2", part: str = "00"
) -> None:
    device = system / "devices" / port
    at = device / f"{port}:1.{int(part)}"
    (at / tty).mkdir(parents=True)
    (at / "bInterfaceNumber").write_text(f"{part}\n")
    for name, text in {"idVendor": "303a", "idProduct": "1001", "product": "JTAG\x1b[2J"}.items():
        (device / name).write_text(f"{text}\n")
    if serial:
        (device / "serial").write_text(f"{serial}\n")
    (system / "class" / tty).mkdir(parents=True)
    (system / "class" / tty / "device").symlink_to(at)


def test_a_board_keeps_its_id_in_another_socket(tmp_path: Path) -> None:
    plug(tmp_path / "a", "ttyACM0", serial="AB0123456")
    plug(tmp_path / "b", "ttyACM3", serial="AB0123456", port="2-4")
    one = boards.look_up("ttyACM0", tmp_path / "a/class")
    two = boards.look_up("ttyACM3", tmp_path / "b/class")
    assert one and two and one.id == two.id and one.has_serial
    assert boards.ID.fullmatch(one.id) and one.name == "JTAG??2J"


@pytest.mark.parametrize("serial", ["", "0001"])
def test_without_a_serial_number_the_socket_counts(tmp_path: Path, serial: str) -> None:
    plug(tmp_path, "ttyUSB0", serial=serial)
    plug(tmp_path, "ttyUSB1", serial=serial, port="1-1.3")
    one, two = (boards.look_up(f"ttyUSB{n}", tmp_path / "class") for n in (0, 1))
    assert one and two and one.id != two.id and not one.has_serial


def test_two_ports_of_one_board_differ(tmp_path: Path) -> None:
    plug(tmp_path / "a", "ttyACM0", serial="AB0123456")
    plug(tmp_path / "b", "ttyACM0", serial="AB0123456", part="02")
    one, two = (boards.look_up("ttyACM0", tmp_path / n / "class") for n in ("a", "b"))
    assert one and two and one.id != two.id


def test_two_boards_with_one_serial_number(tmp_path: Path) -> None:
    plug(tmp_path, "ttyACM0", serial="AB0123456")
    plug(tmp_path, "ttyACM1", serial="AB0123456", port="2-4")
    for tty in ("ttyACM0", "ttyACM1", "ttyS0", "gone"):
        (tmp_path / "sockets" / tty).mkdir(parents=True)
        (tmp_path / "sockets" / tty / "socket").touch()
    found = boards.offered(tmp_path / "sockets", tmp_path / "class")
    assert [board.tty for board in found.values()] == ["ttyACM0"]


# What somebody at the gateway allows


@pytest.mark.parametrize(
    ("text", "still"),
    [("+60", True), ("+0", False), ("-1", False), ("+3700", False), ("nan", False), ("inf", False),
     ("", False), ("soon", False)],
)  # fmt: skip
def test_an_unlock_ends(tmp_path: Path, text: str, still: bool) -> None:
    if text[:1] in "+-" and text:
        text = str(boards.now() + float(text))
    (tmp_path / ONE).write_text(text)
    assert bool(boards.unlocked_for(ONE, tmp_path / "none", tmp_path)) is still


def test_no_way_out_of_the_folder(tmp_path: Path) -> None:
    (tmp_path / "x").touch()
    (tmp_path / "trusted").mkdir()
    assert not boards.unlocked_for("../x", tmp_path / "trusted", tmp_path)


def test_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    board = Board(ONE, "ttyACM0", "303a", "1001", "Board", True)
    for name in ("TRUSTED", "UNLOCKED", "OWED"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(allow, name, tmp_path / name)
    monkeypatch.setattr(allow, "offered", lambda: {ONE: board})
    monkeypatch.setattr(
        allow,
        "unlocked_for",
        lambda i: boards.unlocked_for(i, tmp_path / "TRUSTED", tmp_path / "UNLOCKED"),
    )
    monkeypatch.setattr("os.geteuid", lambda: 0)

    def shows(*arguments: str) -> str:
        assert allow.main(list(arguments)) == 0
        return capsys.readouterr().out

    assert "the scan commands" in shows("list")
    assert "for 60 more min" in shows("unlock", "ttyACM0", "--minutes", "60")
    assert "for good" in shows("trust", ONE)
    assert "the scan commands" in shows("lock", "ttyACM0")
    assert allow.main(["unlock", "ttyACM0", "--minutes", "61"]) == 1
    monkeypatch.setattr(allow, "STOPPED_WITHIN_S", 0.2)
    (tmp_path / "OWED" / ONE).touch()  # nobody could tell it to stop
    assert allow.main(["lock", "ttyACM0"]) == 1
    assert "Pull it out" in capsys.readouterr().err
    assert allow.main(["trust", "ttyUSB9"]) == 1
    monkeypatch.setattr(allow, "offered", lambda: {TWO: replace(board, id=TWO, has_serial=False)})
    assert allow.main(["trust", "ttyACM0"]) == 1
    os.umask(0o077)
    try:
        assert "for 15 more min" in shows("unlock", "ttyACM0")
    finally:
        os.umask(0o022)
    assert (tmp_path / "UNLOCKED" / TWO).stat().st_mode & 0o777 == 0o644
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    assert allow.main(["list"]) == 2
