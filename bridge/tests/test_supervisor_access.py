"""The ways to the Supervisor: its socket, and the host's network with a token.

What the app needs of it (the broker it announces, its version, the sidebar entry, the
connection to Home Assistant) are asked of a stand-in that listens in both places, as
a current Supervisor does: on its socket it knows who is asking and reads no token, on
the network it asks for one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

pytest.importorskip("aiohttp")

from aiohttp import ClientSession, web

from biscuit_bridge import __main__ as entry_point
from biscuit_bridge import ha_devices, supervisor
from biscuit_bridge.access import WRITE_HEADER
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.ha_devices import HaDevices, HaDevicesError
from biscuit_bridge.receiver_admin import ReceiverAdmin
from biscuit_bridge.supervisor import Access, Way

TOKEN = "supervisor-token-0123456789abcdef"
WRITE = {WRITE_HEADER: "1"}
ENTRY = {
    "addon": "core_mosquitto",
    "host": "core-mosquitto",
    "port": 1883,
    "ssl": False,
    "username": "addons",
    "password": "made-up",
}


class Supervisor:
    """What this app asks of the Supervisor, on a socket and on the network."""

    def __init__(self, path: str) -> None:
        self.socket = path
        self.port = 0
        # Each request: the way it came, what it asked, and every token in it.
        self.asked: list[tuple[str, str, list[str]]] = []
        self.refuses = ""  # how it answers a connection to Home Assistant on its socket
        self._loop = asyncio.new_event_loop()
        self._sites: dict[str, web.BaseSite] = {}
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._do(self._start())

    def _do(self, what: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(what, self._loop).result(10)

    async def _start(self) -> None:
        app = web.Application()
        app.router.add_get("/services/mqtt", self._service)
        app.router.add_get("/info", self._info)
        app.router.add_post("/addons/self/options", self._options)
        app.router.add_get("/core/websocket", self._websocket)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        # Bound here: what asyncio binds itself, it removes when it stops (Python 3.13).
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(self.socket)
        self._sites["socket"] = web.SockSite(self._runner, listener)
        await self._sites["socket"].start()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self.port = free.getsockname()[1]
        self._sites["tcp"] = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await self._sites["tcp"].start()

    def shut(self, way: str) -> None:
        """Nobody listens there any more. The socket's file stays where it is."""
        self._do(self._sites[way].stop())

    def close(self) -> None:
        self._do(self._runner.cleanup())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)
        self._loop.close()

    @property
    def over_socket(self) -> Way:
        return Way(socket=self.socket)

    @property
    def over_network(self) -> Way:
        return Way(token=TOKEN, host="127.0.0.1", port=self.port)

    def _refused(self, request: web.Request, tokens: list[str]) -> bool:
        assert request.transport is not None
        family = request.transport.get_extra_info("socket").family
        way = "socket" if family == socket.AF_UNIX else "tcp"
        self.asked.append((way, request.path, tokens))
        if way == "socket":
            assert request.headers["Host"] == "localhost"
            return False
        return tokens != [TOKEN]

    def _of(self, request: web.Request) -> list[str]:
        sent = request.headers.get("Authorization")
        return [] if sent is None else [sent.removeprefix("Bearer ")]

    async def _service(self, request: web.Request) -> web.Response:
        if self._refused(request, self._of(request)):
            return web.json_response({"result": "error"}, status=401)
        return web.json_response({"result": "ok", "data": ENTRY})

    async def _info(self, request: web.Request) -> web.Response:
        if self._refused(request, self._of(request)):
            return web.json_response({"result": "error"}, status=401)
        return web.json_response({"result": "ok", "data": {"supervisor": "2026.12.4"}})

    async def _options(self, request: web.Request) -> web.Response:
        if self._refused(request, self._of(request)):
            return web.json_response({"result": "error"}, status=401)
        assert await request.json() == {"ingress_panel": True}
        return web.json_response({"result": "ok", "data": {}})

    async def _websocket(self, request: web.Request) -> web.StreamResponse:
        if self.refuses == "http":  # Home Assistant is starting, or the app may not
            self._refused(request, self._of(request))
            return web.Response(status=502)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        # Both ways wait for the client's message before they go on.
        await ws.send_json({"type": "auth_required", "ha_version": "2026.12.3"})
        auth = await ws.receive_json(timeout=5)
        assert auth.pop("type") == "auth"
        if self._refused(request, list(auth.values())) or self.refuses == "auth":
            await ws.send_json({"type": "auth_invalid", "message": "Invalid access"})
            return ws
        await ws.send_json({"type": "auth_ok", "ha_version": "2026.12.3"})
        async for message in ws:
            asked = json.loads(message.data)
            answer = {"devices": [], "api": 1, "oldest": 1}
            await ws.send_json(
                {"id": asked["id"], "type": "result", "success": True, "result": answer}
            )
        return ws


@pytest.fixture
def hassio(tmp_path):
    instance = Supervisor(str(tmp_path / "s.sock"))
    yield instance
    instance.close()


def biscuits(access: Access) -> list[dict[str, Any]]:
    """What Home Assistant says its Biscuits are, over a connection of its own."""

    async def ask() -> list[dict[str, Any]]:
        client = HaDevices(access, timeout=5)
        try:
            return await client.devices()
        finally:
            await client.close()

    return asyncio.run(ask())


def everything(access: Access, done) -> None:
    """The broker, the version, the sidebar entry and the connection to Home Assistant."""
    assert supervisor.mqtt_service(access, timeout=5).host == "core-mosquitto"
    assert supervisor.installed_version(access, timeout=5) == (2026, 12, 4)
    done.unlink(missing_ok=True)
    assert supervisor.offer_sidebar_entry(access, done, timeout=5) is True
    assert biscuits(access) == []


ASKED = ["/services/mqtt", "/info", "/addons/self/options", "/core/websocket"]


@pytest.mark.parametrize(
    ("ways", "shut", "taken", "tokens"),
    [
        (["over_socket"], [], "socket", []),
        (["over_network"], [], "tcp", [TOKEN]),
        (["over_socket", "over_network"], [], "socket", []),
        (["over_socket", "over_network"], ["socket"], "tcp", [TOKEN]),
        (["over_socket"], ["tcp"], "socket", []),
        (["over_network"], ["socket"], "tcp", [TOKEN]),
    ],
)
def test_everything_works_either_way(hassio, tmp_path, caplog, ways, shut, taken, tokens):
    """With the socket alone, with the network alone, and with both. The socket goes first."""
    caplog.set_level(logging.INFO, logger="biscuit_bridge")
    access = Access(*(getattr(hassio, way) for way in ways))
    for way in shut:
        hassio.shut(way)
    assert access.used == ""
    everything(access, tmp_path / "done")
    # Each asked once, over one way, and nothing secret sent to who knows already.
    assert hassio.asked == [(taken, path, tokens) for path in ASKED]
    assert access.used == taken
    said = [r.getMessage() for r in caplog.records if "reaching the Supervisor" in r.getMessage()]
    assert len(said) == 1
    assert ("socket could not be opened: ConnectionRefusedError" in said[0]) is (
        "socket" in shut and "over_socket" in ways
    )
    assert TOKEN not in caplog.text


def test_a_socket_that_is_named_and_not_there_is_no_way(hassio, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.supervisor")
    access = Access(Way(socket=str(tmp_path / "missing.sock")), hassio.over_network)
    everything(access, tmp_path / "done")
    assert {way for way, _path, _tokens in hassio.asked} == {"tcp"}
    assert "socket could not be opened: FileNotFoundError" in caplog.text


@pytest.mark.parametrize("ask", [supervisor.mqtt_service, biscuits])
def test_the_socket_is_taken_again_as_soon_as_it_answers(hassio, tmp_path, ask):
    """The Supervisor restarts while the app runs: it is looked for at every request."""
    path = tmp_path / "later.sock"
    access = Access(Way(socket=str(path)), hassio.over_network)
    ask(access)
    assert access.used == "tcp"
    path.symlink_to(hassio.socket)
    ask(access)
    assert access.used == "socket"
    assert [way for way, _path, _tokens in hassio.asked] == ["tcp", "socket"]


def test_what_was_asked_over_the_socket_is_not_asked_again(tmp_path):
    """No answer is not the same as nobody there: the Supervisor may have done it."""
    path = tmp_path / "silent.sock"
    with (
        socket.socket(socket.AF_UNIX) as listener,
        socket.create_server(("127.0.0.1", 0)) as network,
    ):
        listener.bind(str(path))
        listener.listen(1)
        network.settimeout(0.2)
        over_network = Way(token=TOKEN, host="127.0.0.1", port=network.getsockname()[1])
        access = Access(Way(socket=str(path)), over_network)
        done = tmp_path / "done"
        assert supervisor.offer_sidebar_entry(access, done, timeout=0.2) is False
        assert done.exists()  # asked, so it is not asked at the next start either
        with pytest.raises(TimeoutError):
            network.accept()


@pytest.mark.parametrize("refuses", ["http", "auth"])
def test_what_the_socket_refuses_is_not_asked_over_the_network(hassio, caplog, refuses):
    """Home Assistant starts, or does not want this app: the Supervisor was reached, which
    the log and the support diagnostics say, and the token stays here."""
    caplog.set_level(logging.INFO, logger="biscuit_bridge.supervisor")
    hassio.refuses = refuses
    access = Access(hassio.over_socket, hassio.over_network)
    with pytest.raises(HaDevicesError):
        biscuits(access)
    assert hassio.asked == [("socket", "/core/websocket", [])]
    assert access.used == "socket"
    assert "reaching the Supervisor over the socket it gave this app" in caplog.text


def test_nobody_there_at_all_is_said_as_before(hassio, tmp_path):
    access = Access(hassio.over_socket, hassio.over_network)
    hassio.shut("socket")
    hassio.shut("tcp")
    with pytest.raises(supervisor.NotAsked) as refusal:
        supervisor.mqtt_service(access, timeout=1)
    assert refusal.value.reason == supervisor.UNREACHABLE
    assert supervisor.offer_sidebar_entry(access, tmp_path / "done", timeout=1) is False
    assert not (tmp_path / "done").exists()

    async def ask() -> None:
        client = HaDevices(access, timeout=1)
        with pytest.raises(HaDevicesError) as err:
            await client.devices()
        assert err.value.code == ha_devices.UNAVAILABLE
        await client.close()

    asyncio.run(ask())
    assert access.used == ""


def test_without_a_supervisor_nothing_is_contacted(tmp_path):
    with pytest.raises(supervisor.ServiceUnavailable) as refusal:
        supervisor.mqtt_service(Access())
    assert refusal.value.reason == supervisor.NO_SUPERVISOR
    assert supervisor.offer_sidebar_entry(Access(), tmp_path / "done") is False


@pytest.mark.parametrize(
    ("environment", "ways"),
    [
        ({}, ()),
        ({"SUPERVISOR_SOCKET": "", "SUPERVISOR_TOKEN": ""}, ()),
        ({"SUPERVISOR_TOKEN": TOKEN}, (Way(token=TOKEN),)),
        ({"SUPERVISOR_SOCKET": "/run/x.sock"}, (Way(socket="/run/x.sock"),)),
        (
            {"SUPERVISOR_TOKEN": TOKEN, "SUPERVISOR_SOCKET": "/run/x.sock"},
            (Way(socket="/run/x.sock"), Way(token=TOKEN)),
        ),
    ],
)
def test_the_ways_are_what_the_container_was_given(environment, ways):
    access = Access.from_environment(environment)
    assert access.ways == ways
    assert TOKEN not in repr(access.ways) + repr(access)


def test_the_app_asks_over_the_socket_it_was_given(hassio, tmp_path, monkeypatch):
    """From the container's environment to the requests and to what the interface says
    of them, without a token anywhere."""
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    monkeypatch.setenv("SUPERVISOR_SOCKET", hassio.socket)

    async def nothing(_self) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(ReceiverAdmin, "diagnostics", nothing)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    said: list[dict[str, Any]] = []

    class Runner:
        def __init__(self, _cfg, publisher, **_k) -> None:
            self.publisher = publisher
            self.loops: list[Callable[[], Coroutine[Any, Any, None]]] = []

        def look_after(self, _name, loop) -> None:
            self.loops.append(loop)

        def state_snapshot(self) -> dict[str, Any]:
            return {}

        async def run(self) -> int:
            running = [asyncio.create_task(loop()) for loop in self.loops]
            await asyncio.to_thread(self.publisher._service)
            async with asyncio.timeout(5):
                # Its version is asked for when somebody opens the page through ingress.
                while {path for _way, path, _tokens in hassio.asked} != {*ASKED} - {"/info"}:
                    await asyncio.sleep(0.01)
            for task in running:
                task.cancel()
            url = f"http://127.0.0.1:{port}/app/api/receiver/diagnostics"
            async with ClientSession() as browser, browser.post(url, headers=WRITE) as answer:
                said.append(await answer.json())
            return 0

    monkeypatch.setattr(entry_point, "Runner", Runner)
    cfg = BridgeConfig()
    cfg.webui.host, cfg.webui.port = "127.0.0.1", port
    cfg.receiver.admin_socket = str(tmp_path / "admin.sock")
    cfg.mqtt.connection = "homeassistant"
    cfg.homeassistant.devices = True
    cfg.homeassistant.sidebar_marker = str(tmp_path / "done")
    assert asyncio.run(entry_point._amain(cfg)) == 0
    assert {(way, tuple(tokens)) for way, _path, tokens in hassio.asked} == {("socket", ())}
    assert [document["supervisor"] for document in said] == ["socket"]
