"""The serial devices of gateways (``gateways.py``): with the real guard, and with a rude one."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import stat
from collections.abc import AsyncIterator, Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from boards.firmwares import EvilM5, GhostEsp, Sniffer802154
from boards.gateway import NODE, Gateway, Way, until
from boards.house import ASKING, PACE

from biscuit_bridge import gateways as module
from biscuit_bridge.adapters import MANAGED
from biscuit_bridge.boards import BoardService
from biscuit_bridge.gateways import PATH, SAID, STOPS, TOLD, Gateways
from biscuit_bridge.platform.registry import Endpoint, Registry
from biscuit_bridge.routes import RouteKind, line_transport, link_opener
from biscuit_bridge.sighting import Policy
from biscuit_bridge.transports import link
from biscuit_bridge.transports.link import LinkLost

AP = "02:AA:00:00:00:01"
DEVICE = "0123456789abcdef"
WHERE = f"{NODE}/{DEVICE}"


@pytest.fixture(autouse=True)
def _here(monkeypatch: pytest.MonkeyPatch) -> None:
    # Whoever runs the tests is the controller too, also where that is root.
    monkeypatch.setattr(module, "CONTROLLER", os.getuid())
    monkeypatch.setattr(link, "INITIAL_BACKOFF_S", 0.02)


# -- with the guard of the gateway --------------------------------------------------


class App:
    """The bridge's boards, with gateways and without anything else."""

    def __init__(self, folder: Path, away: float = 30.0) -> None:
        self.gateways = Gateways(folder / "bridge.sock", away=away, idle=0.05)
        self.boards = BoardService(
            Registry.load(folder / "devices.json"),
            lambda table: Policy("raw", b"", -100, table.ref_key),
            partial(line_transport, gateways=self.gateways),
            gateways=self.gateways,
            pace=PACE,
            retry=0.02,
            asking=ASKING,
        )

    @contextlib.asynccontextmanager
    async def on(self) -> AsyncIterator[App]:
        loops = [asyncio.create_task(one.run()) for one in (self.gateways, self.boards)]
        try:
            yield self
        finally:
            for loop in loops:
                loop.cancel()
            await asyncio.wait(loops)

    async def add(self, title: str) -> str:
        await until(self.gateways.machines, "the gateway is connected")
        await until(lambda: any(one.devices for one in self.gateways.machines()), "its devices")
        for place in (await self.boards.look())["places"]:
            if place["title"] == title:
                said = await self.boards.ask(place["place"])
                assert said["can_add"], said
                one = str((await self.boards.add(place["place"], "Attic"))["device_id"])
                await until(partial(self._is_ready, one), "ready")
                return one
        raise AssertionError(f"{title} is not listed")

    def _is_ready(self, board: str) -> bool:
        return self.boards.state(board) == "ready"

    def heard(self, board: str) -> list[str]:
        return [one["name"] for one in self.boards.snapshot(board, 50)["items"]]


def with_a_gateway(
    folder: Path,
    check: Callable[[App, Gateway, Way], Awaitable[None]],
    away: float = 30.0,
) -> None:
    async def main() -> None:
        app = App(folder, away)
        way = Way(folder / "uplink.sock", folder / "bridge.sock")
        async with (
            app.on(),
            way.open(),
            Gateway(folder, folder / "uplink.sock", away).on() as there,
        ):
            async with asyncio.timeout(40):
                await check(app, there, way)

    asyncio.run(main())


@pytest.mark.parametrize(
    ("firmware", "busy"),
    [(GhostEsp, "running"), (EvilM5, "module"), (Sniffer802154, "receiving")],
)
def test_a_board_on_a_gateway_is_found_asked_added_and_scans(tmp_path, firmware, busy):
    async def check(app: App, there: Gateway, way: Way) -> None:
        board = await there.plug("ttyACM0", firmware())
        await until(lambda: any(one.devices for one in app.gateways.machines()))
        looked = await app.boards.look()
        assert looked["gateways"] == [{"name": "Dachboden ä", "devices": 1}]
        (place,) = looked["places"]
        assert board.received == []  # looking opens nothing
        assert {key: place[key] for key in ("route", "title", "address", "can_ask", "why_not")} == {
            "route": "gateway",
            "title": "Board at ttyACM0",
            "address": "Dachboden ä",
            "can_ask": True,
            "why_not": "",
        }
        assert "ESP32" in place["hint"]
        one = await app.add("Board at ttyACM0")
        shown = app.boards.describe(one)
        assert (shown["route"], shown["state"]) == ("gateway", "ready")
        (again,) = (await app.boards.look())["places"]
        assert (again["can_ask"], again["why_not"]) == (False, "ours")

        await app.boards.listen(one, shown["topics"][:1], 60)
        await until(lambda: getattr(board, busy), "it scans")
        assert app.boards.describe(one)["scanning"]
        await app.boards.stop(one)
        await until(lambda: not getattr(board, busy), "it stopped")

    with_a_gateway(tmp_path, check)


def test_what_a_board_hears_arrives_and_a_scan_outlives_a_broken_line(tmp_path):
    async def check(app: App, there: Gateway, way: Way) -> None:
        board = await there.plug("ttyACM0", GhostEsp())
        one = await app.add("Board at ttyACM0")
        await app.boards.listen(one, ["networks"], 60)
        await until(lambda: board.running == "wifi", "it scans")
        board.hears_network(AP, b"before", -40, 1)
        await until(lambda: "before" in app.heard(one), "heard")
        told = list(board.received)
        for name in ("meanwhile", "once more"):
            way.there = False
            way.cut()
            await until(lambda: not app.gateways.machines(), "the line is broken")
            board.hears_network(AP[:-1] + str(len(name)), name.encode(), -40, 1)
            await asyncio.sleep(0.1)
            way.there = True
            await until(lambda name=name: name in app.heard(one), "nothing is lost")
        # Neither asked anew nor stopped: the board has noticed nothing.
        assert (board.received, board.running) == (told, "wifi")
        await app.boards.stop(one)
        await until(lambda: board.running is None, "it can be told to stop")

    with_a_gateway(tmp_path, check)


def test_the_gateway_stops_a_scan_when_the_app_is_away_for_too_long(tmp_path):
    async def check(app: App, there: Gateway, way: Way) -> None:
        board = await there.plug("ttyACM0", GhostEsp())
        one = await app.add("Board at ttyACM0")
        await app.boards.listen(one, ["networks"], 60)
        await until(lambda: board.running == "wifi", "it scans")
        way.there = False
        way.cut()
        await until(lambda: board.running is None, "the gateway told it to stop")
        await until(lambda: app.boards.state(one) == "away", "and here it is away")
        await until(lambda: app.boards.describe(one)["why"] == "gateway_away", "with the reason")
        way.there = True
        await until(lambda: app.boards.state(one) == "ready", "it comes back by itself")
        await until(lambda: board.running == "wifi", "and goes on with its scan")

    with_a_gateway(tmp_path, check, away=0.4)


def test_the_boards_are_told_to_stop_when_the_app_ends(tmp_path):
    async def main() -> None:
        way = Way(tmp_path / "uplink.sock", tmp_path / "bridge.sock")
        app = App(tmp_path)
        async with way.open(), Gateway(tmp_path, tmp_path / "uplink.sock").on() as there:
            board = await there.plug("ttyACM0", GhostEsp())
            async with app.on():
                one = await app.add("Board at ttyACM0")
                await app.boards.listen(one, ["networks"], 60)
                await until(lambda: board.running == "wifi", "it scans")
            # Long before the half minute after which the gateway does it.
            await until(lambda: board.running is None, "it stopped")

    asyncio.run(main())


def test_the_lines_that_end_a_scan_are_those_of_the_firmwares():
    for name, stops in STOPS.items():
        sent = MANAGED[name]().encode_stop().decode().split()
        # Evil-M5's adapter says "home" for a scan of its own only, and takes json off with it.
        assert name == "evil_m5" or " ".join(stops).split() == sent, name
    assert set(STOPS) == set(MANAGED), "a new firmware needs a line here"


# -- with one that this test plays ---------------------------------------------------


class Rude:
    """The gateway's end, word for word."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self.ws = ws

    async def say(self, **message: Any) -> None:
        await self.ws.send_str(json.dumps(message))

    async def has(self, *devices: str) -> None:
        listed = [
            {"id": one, "vendor": "303a", "product": "1001", "name": "x", "has_serial": True,
             "unlocked": False}
            for one in devices
        ]  # fmt: skip
        await self.say(type="devices", version=1, devices=listed)

    async def asked(self) -> dict[str, Any]:
        answer = await self.ws.receive_json(timeout=5)
        assert isinstance(answer, dict)
        return answer

    async def device_says(self, stream: int, at: int, data: bytes) -> None:
        await self.ws.send_bytes(SAID.pack(stream, at) + data)

    async def ended(self) -> bool:
        while True:
            message = await self.ws.receive(timeout=5)
            if message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                return True


Connect = Callable[..., Awaitable[Rude]]


def with_a_rude_one(
    folder: Path, check: Callable[[Gateways, Connect], Awaitable[None]], away: float = 30.0
) -> None:
    async def main() -> None:
        gateways = Gateways(folder / "bridge.sock", away=away, idle=0.05)
        running = asyncio.create_task(gateways.run())
        connector = aiohttp.UnixConnector(str(folder / "bridge.sock"))
        async with aiohttp.ClientSession(connector=connector) as http:

            async def connect(node: str = NODE, name: str = "G", ready: bool = True) -> Rude:
                headers = {module.ID_HEADER: node, module.NAME_HEADER: name}
                rude = Rude(await http.ws_connect("http://x" + PATH, headers=headers))
                if ready:
                    await rude.has(DEVICE)
                    await until(lambda: any(one.devices for one in gateways.machines()))
                return rude

            await until((folder / "bridge.sock").exists)
            try:
                async with asyncio.timeout(20):
                    await check(gateways, connect)
            finally:
                running.cancel()
                await asyncio.wait([running])

    asyncio.run(main())


async def opened(gateways: Gateways, rude: Rude, stream: int = 7) -> link.ByteLink:
    opening = asyncio.create_task(gateways.opener(WHERE, ("stop",))())
    asked = await rude.asked()
    request = asked.pop("request")
    assert asked == {"type": "open", "device": DEVICE, "mode": "commands", "stops": ["stop"]}
    await rude.say(type="opened", request=request, stream=stream, mode="commands", next=0)
    return await opening


def test_only_the_controller_may_call(tmp_path, monkeypatch):
    async def check(gateways: Gateways, connect: Connect) -> None:
        at = os.stat(tmp_path / "bridge.sock")
        assert stat.S_IMODE(at.st_mode) == 0o660
        for own, controller in ((0, os.getuid() + 1), (os.getuid() + 1, os.getuid())):
            monkeypatch.setattr(module, "CONTROLLER", controller)
            monkeypatch.setattr(module.os, "getuid", lambda own=own: own)
            with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
                await connect()
            assert refused.value.status == 403
            monkeypatch.undo()
        assert gateways.machines() == []

    with_a_rude_one(tmp_path, check)


def test_the_socket_takes_the_place_of_an_old_one_and_of_nothing_else(tmp_path):
    path = tmp_path / "bridge.sock"
    with socket.socket(socket.AF_UNIX) as left:
        left.bind(str(path))
    module._listen(path).close()
    path.unlink()
    path.write_text("somebody's")
    with pytest.raises(FileExistsError):
        module._listen(path)
    assert path.read_text() == "somebody's"


@pytest.mark.parametrize("node", ["", "n_1", NODE + "/x", "x" * 28])
def test_a_machine_without_a_proper_id_is_not_let_in(tmp_path, node):
    async def check(gateways: Gateways, connect: Connect) -> None:
        with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
            await connect(node)
        assert refused.value.status == 400

    with_a_rude_one(tmp_path, check)


GARBLED = [
    "{",
    "[]",
    "[" * 5000,
    '{"type": "please"}',
    '{"type": "devices", "version": 2, "devices": []}',
    '{"type": "devices", "version": 1}',
    '{"type": "devices", "version": 1, "devices": ["x"]}',
    '{"type": "devices", "version": 1, "devices": [{"id": "../../etc"}]}',
    json.dumps({"type": "devices", "version": 1, "devices": [{"id": DEVICE}] * 65}),
    '{"type": "opened", "request": 1, "stream": -1, "next": 0}',
    '{"type": "opened", "request": true, "stream": 1, "next": 0}',
    '{"type": "closed", "stream": 7, "why": "a name of somebody"}',
    '{"type": "written"}',
    b"",
    SAID.pack(1, 0),
    SAID.pack(1, 0) + b"x" * 4097,
]


@pytest.mark.parametrize("message", GARBLED)
def test_what_cannot_be_read_ends_the_connection(tmp_path, message):
    async def check(gateways: Gateways, connect: Connect) -> None:
        rude = await connect()
        if isinstance(message, str):
            await rude.ws.send_str(message)
        else:
            await rude.ws.send_bytes(message)
        assert await rude.ended()
        await until(lambda: not gateways.machines())

    with_a_rude_one(tmp_path, check)


def test_names_from_outside_are_shown_as_one_line_of_text(tmp_path):
    async def check(gateways: Gateways, connect: Connect) -> None:
        rude = await connect(name="%1B%5B31mroom%0A" + "x" * 200, ready=False)
        await rude.say(
            type="devices",
            version=1,
            devices=[{"id": DEVICE, "vendor": "<b>", "product": 5, "name": "a\u202e\x00b"}],
        )
        await until(lambda: any(one.devices for one in gateways.machines()))
        (machine,) = gateways.machines()
        assert machine.name == ("[31mroom" + "x" * 200)[:64]
        (device,) = machine.devices
        assert (device.vendor, device.product, device.name) == ("", "", "ab")

    with_a_rude_one(tmp_path, check)


def test_bytes_go_both_ways_and_a_refusal_ends_the_link(tmp_path):
    async def check(gateways: Gateways, connect: Connect) -> None:
        rude = await connect()
        one = await opened(gateways, rude)
        assert await one.read() == b""
        await rude.device_says(7, 0, b"ab")
        await rude.device_says(99, 0, b"nobody's")
        await rude.device_says(7, 2, b"cd")
        got = b""
        while len(got) < 4:
            got += await one.read()
        assert got == b"abcd"

        writing = asyncio.create_task(one.write(b"version\n"))
        sent = await rude.ws.receive_bytes(timeout=5)
        stream, request = TOLD.unpack_from(sent)
        assert (stream, sent[TOLD.size :]) == (7, b"version\n")
        await asyncio.sleep(0)
        assert not writing.done(), "it waits for the gateway"
        await rude.say(type="written", request=request)
        await writing

        writing = asyncio.create_task(one.write(b"attack\n"))
        _, request = TOLD.unpack_from(await rude.ws.receive_bytes(timeout=5))
        await rude.say(type="refused", request=request, why="not_on_the_list")
        with pytest.raises(LinkLost):
            await writing
        await one.close()
        assert (await rude.asked())["type"] == "close"
        await one.close()  # once is enough
        await rude.has()
        await until(lambda: not gateways.machines()[0].devices)

    with_a_rude_one(tmp_path, check)


@pytest.mark.parametrize(
    ("why", "cause"),
    [("not_there", "not_there"), ("in_use", "in_use"), ("stopping", "gateway_busy"),
     ("disk_full", "gateway_busy"), ("something_new", "gateway_busy")],
)  # fmt: skip
def test_a_device_that_is_refused_says_why(tmp_path, why, cause):
    async def check(gateways: Gateways, connect: Connect) -> None:
        rude = await connect()
        opening = asyncio.create_task(gateways.opener(WHERE)())
        asked = await rude.asked()
        assert "stops" not in asked
        await rude.say(type="refused", request=asked["request"], why=why)
        with pytest.raises(LinkLost) as lost:
            await opening
        assert link.cause(lost.value) == cause

    with_a_rude_one(tmp_path, check)


def test_a_gap_ends_the_link_and_lets_go_of_the_device(tmp_path):
    async def check(gateways: Gateways, connect: Connect) -> None:
        rude = await connect()
        one = await opened(gateways, rude)
        await rude.device_says(7, 1, b"b")
        with pytest.raises(LinkLost):
            while True:
                await one.read()
        asked = await rude.asked()
        assert (asked["type"], asked["stream"]) == ("close", 7)

    with_a_rude_one(tmp_path, check)


def test_what_nobody_reads_does_not_pile_up(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "_MOST_UNREAD", 8000)

    async def check(gateways: Gateways, connect: Connect) -> None:
        rude = await connect()
        one = await opened(gateways, rude)
        for at in range(3):
            await rude.device_says(7, at * 4000, b"x" * 4000)
        assert (await rude.asked())["type"] == "close"
        got = b""
        with pytest.raises(LinkLost):
            while True:
                got += await one.read()
        assert len(got) == 8000

    with_a_rude_one(tmp_path, check)


def test_a_device_is_let_go_when_whoever_wanted_it_has_given_up(tmp_path):
    """The answer comes late, and also at the very moment."""

    async def check(gateways: Gateways, connect: Connect) -> None:
        rude = await connect()
        for late in (True, False):
            opening = asyncio.create_task(gateways.opener(WHERE)())
            request = (await rude.asked())["request"]
            answer = {"type": "opened", "request": request, "stream": 7, "next": 0}
            if late:
                opening.cancel()
                await asyncio.sleep(0)
                await rude.say(**answer)
            else:
                (connection,) = gateways._machines.values()
                connection._heard(json.dumps(answer))
                opening.cancel()
            with pytest.raises(asyncio.CancelledError):
                await opening
            asked = await rude.asked()
            assert (asked["type"], asked["stream"]) == ("close", 7)
            assert not connection._streams if not late else True

    with_a_rude_one(tmp_path, check)


def test_a_new_connection_goes_on_where_the_old_one_was(tmp_path):
    async def check(gateways: Gateways, connect: Connect) -> None:
        first = await connect()
        one = await opened(gateways, first)
        await first.device_says(7, 0, b"abc")
        assert await one.read() == b"abc"
        # Nobody has noticed yet that the first one is dead, and something waits in it.
        writing = asyncio.create_task(one.write(b"stop\n"))
        await first.ws.receive_bytes(timeout=5)
        second = await connect(ready=False)
        assert await first.ended()
        with pytest.raises(LinkLost):
            await writing
        # Nothing goes out before the gateway has said that it still has the device.
        writing = asyncio.create_task(one.write(b"info\n"))
        await second.has(DEVICE)
        asked = await second.asked()
        assert (asked["type"], asked["stream"], asked["next"]) == ("open", 7, 3)
        await second.say(type="opened", request=asked["request"], stream=7, next=3)
        await second.device_says(7, 3, b"def")
        assert await one.read() == b"def"
        _, request = TOLD.unpack_from(await second.ws.receive_bytes(timeout=5))
        await second.say(type="written", request=request)
        await writing
        assert len(gateways.machines()) == 1

    with_a_rude_one(tmp_path, check)


@pytest.mark.parametrize("answer", ["gap", "refused", "nothing"])
def test_a_link_that_cannot_go_on_ends(tmp_path, answer):
    async def check(gateways: Gateways, connect: Connect) -> None:
        first = await connect()
        one = await opened(gateways, first)
        await first.ws.close()
        if answer != "nothing":
            second = await connect()
            request = (await second.asked())["request"]
            if answer == "gap":
                await second.say(type="opened", request=request, stream=7, next=5)
                assert (await second.asked())["type"] == "close"
            else:
                await second.say(type="refused", request=request, why="not_there")
        with pytest.raises(LinkLost):
            while True:
                await one.read()
        with pytest.raises(LinkLost):
            await one.write(b"stop\n")
        assert gateways._waiting == {}

    with_a_rude_one(tmp_path, check, away=0.3 if answer == "nothing" else 30.0)


def test_a_gateway_that_is_not_there_is_the_reason(tmp_path):
    async def main() -> None:
        with pytest.raises(LinkLost) as lost:
            await Gateways(tmp_path / "s").opener(WHERE)()
        assert link.cause(lost.value) == "gateway_away"

    asyncio.run(main())


def test_a_place_on_a_gateway_is_two_ids_and_nothing_else(tmp_path):
    gateways = Gateways(tmp_path / "s")
    link_opener(Endpoint(RouteKind.GATEWAY, WHERE), None, gateways)
    for where in (NODE, f"{NODE}/", f"{NODE}/../x", f"{WHERE}\n", f"{WHERE}/a", WHERE.upper()):
        with pytest.raises(ValueError):
            link_opener(Endpoint(RouteKind.GATEWAY, where), None, gateways)
        with pytest.raises(ValueError):
            gateways.opener(where)
    with pytest.raises(ValueError):
        link_opener(Endpoint(RouteKind.GATEWAY, WHERE))
