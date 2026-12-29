"""Machines at other places that join the platform inside the app of Home Assistant."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import quote

import aiohttp
import pytest
from aiohttp import web
from bench import ROOT, Certificates, FakeNode, Machine, Platform, platform, run, until
from page import page
from test_house import ALEX
from test_nodes import NODE_PYTHON, another_machine, sdrctl_join
from test_stream import SIGNAL, strongest

from cookie_jar_sdr.api.door import NAME_HEADER, PERSON_HEADER
from cookie_jar_sdr.contracts import ContractError
from cookie_jar_sdr.controller import service as controller_service
from cookie_jar_sdr.gate import service as gate_service
from cookie_jar_sdr.interface import OPERATIONS, stream
from cookie_jar_sdr.interface.operations import HOUSE_OPERATIONS
from cookie_jar_sdr.link import Call, CallClient
from cookie_jar_sdr.link.joining import NodeKey, from_text
from cookie_jar_sdr.link.media import MEDIA_PATH
from cookie_jar_sdr.link.nodes import NODE_PATH, SERIAL_PATH
from cookie_jar_sdr.link.ways import API, Local, Remote, Unreachable
from cookie_jar_sdr.uplink.service import relay as uplink

PERSON = {PERSON_HEADER: ALEX[0], NAME_HEADER: "Alex%20Smith"}


@pytest.fixture(scope="module")
def certificates(tmp_path_factory):
    folder = tmp_path_factory.mktemp("certificates")
    return Certificates(folder / "ours"), Certificates(folder / "false")


class Gate:
    """The program, at a port of this machine."""

    def __init__(self, run_dir: Path, certificate: tuple[Path, Path]) -> None:
        self._run = run_dir
        self._certificate = certificate
        self.process: asyncio.subprocess.Process | None = None
        self.port = 0
        self.lines: list[str] = []

    @property
    def url(self) -> str:
        # The certificate has another name in it, and does not say this number.
        return f"https://127.0.0.1:{self.port}"

    async def __aenter__(self) -> Gate:
        certificate, key = map(str, self._certificate)
        self.process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-m", "cookie_jar_sdr.gate"),
            stderr=asyncio.subprocess.PIPE,
            env={
                "PATH": os.environ["PATH"],
                "PYTHONPATH": str(ROOT),
                "SDR_RUN_DIR": str(self._run),
                "SDR_GATE_LISTEN": f"127.0.0.1:{self.port}",
                "SDR_GATE_CERTIFICATE": certificate,
                "SDR_GATE_KEY": key,
            },
        )
        assert self.process.stderr
        async for line in self.process.stderr:
            self.lines.append(line.decode())
            if found := re.search(r"ready at port (\d+)", self.lines[-1]):
                self.port = int(found[1])
                self._reading = asyncio.create_task(self._read())
                await until(self._can_be_stopped)
                return self
        raise AssertionError("".join(self.lines))

    async def _can_be_stopped(self) -> bool:
        """From here on it ends in order when it is told to."""
        assert self.process
        status = Path(f"/proc/{self.process.pid}/status").read_text()
        caught = int(status.split("SigCgt:")[1].split()[0], 16)
        return bool(caught >> (signal.SIGTERM - 1) & 1)

    async def _read(self) -> None:
        assert self.process and self.process.stderr
        async for line in self.process.stderr:
            self.lines.append(line.decode())

    async def stop(self) -> None:
        assert self.process
        if self.process.returncode is None:
            self.process.send_signal(signal.SIGTERM)
            assert await asyncio.wait_for(self.process.wait(), 10) == 0
        await self._reading

    async def __aexit__(self, *_: object) -> None:
        await self.stop()


@contextlib.asynccontextmanager
async def house(
    ours: Certificates, own: tuple[Path, Path] | None = None
) -> AsyncIterator[tuple[Platform, Gate]]:
    """The platform inside the app, with a gate."""
    own = own or ours.alone
    async with platform(own[0], in_house=True) as p, Gate(p.paths.run, own) as gate:
        yield p, gate


async def invited(p: Platform, gate: Gate, name: str = "Shed") -> str:
    made = await p.ask("enrolments.create", {"name": name, "url": gate.url}, person=ALEX)
    if made.code == "password_needed":
        await p.ask("account.confirm", person=ALEX)
        made = await p.ask("enrolments.create", {"name": name, "url": gate.url}, person=ALEX)
    assert made.status == 200, made.data
    return str(made.data["text"])


async def let_in(p: Platform, gate: Gate, folder: Path) -> NodeKey:
    file = folder / "node.json"
    code, _, err = await sdrctl_join(file, await invited(p, gate))
    assert (code, err) == (0, "")
    key = NodeKey.load(file)
    place = {"node_id": key.node_id}
    changed = await p.ask("nodes.change", {"admitted": True}, person=ALEX, places=place)
    assert changed.status == 200
    return key


def test_a_machine_elsewhere_brings_its_radio_into_the_app(tmp_path, certificates):
    """All of the way: the text, the yes, the spectrum of its radio, and the end."""
    ours, _ = certificates

    async def check():
        async with house(ours) as (p, gate):
            key = await let_in(p, gate, tmp_path)
            assert key.pinned
            place = {"node_id": key.node_id}
            with another_machine(tmp_path) as paths:
                async with Machine(paths, key) as machine, page(p, **PERSON) as one:
                    machine.plug(**SIGNAL)
                    radio = (await one.told(stream.RadioNow)).radio.device
                    assert radio.node_id == key.node_id
                    here = {"device_id": radio.device_id}
                    for name, body in (
                        ("devices.change", {"enabled": True}),
                        ("lease.take", {}),
                        ("session.open", {"centre_hz": 100_000_000, "sample_rate_sps": 1_000_000}),
                    ):
                        done = await p.ask(name, body, person=ALEX, places=here)
                        assert done.status == 200, done.data
                    await one.watch(radio.device_id, size=1024)
                    frame = await one.frame()
                    assert abs(strongest(frame) - 100_200_000) <= 1_000_000 / 1024

                    # The gate starts again, and everything carries on by itself.
                    await gate.stop()
                    async with gate:
                        await one.frame(patience_s=20)
                        # From here on it is somebody else's machine.
                        shut = {"admitted": False}
                        done = await p.ask("nodes.change", shut, person=ALEX, places=place)
                        assert done.status == 200, done.data
                        await until(lambda: not p.controller.registry._links)
                        listed = (await p.ask("nodes.list", person=ALEX)).data["nodes"]
                        states = {node["node_id"]: node["state"] for node in listed}
                        assert states[key.node_id] == "revoked"
                        async with Remote(key.url, key.authority, pinned=True) as way:
                            with pytest.raises(ContractError) as refused:
                                await way.connect(key.key)
                            assert refused.value.code == "not_signed_in"

    run(check())


class Bridge:
    """A stand-in for the bridge of the app, which says back what it is told."""

    def __init__(self, p: Platform) -> None:
        self.path = p.paths.serial_socket
        self.there: list[web.WebSocketResponse] = []
        self.said: list[tuple[str | None, str | None]] = []
        #: Called before a connection is taken.
        self.before = lambda: asyncio.sleep(0)

    async def _take(self, request: web.Request) -> web.WebSocketResponse:
        self.said.append(
            (request.headers.get("X-Gateway-Id"), request.headers.get("X-Gateway-Name"))
        )
        await self.before()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.there.append(ws)
        async for message in ws:
            if message.type is aiohttp.WSMsgType.TEXT:
                await ws.send_str(message.data)
            else:
                await ws.send_bytes(message.data)
        self.there.remove(ws)
        return ws

    async def __aenter__(self) -> Bridge:
        app = web.Application()
        app.router.add_get(SERIAL_PATH, self._take)
        self._runner = web.AppRunner(app, shutdown_timeout=1)
        await self._runner.setup()
        await web.UnixSite(self._runner, str(self.path)).start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._runner.cleanup()
        self.path.unlink(missing_ok=True)


async def why(way: Local, path: str = SERIAL_PATH) -> str:
    with pytest.raises((ContractError, Unreachable)) as refusal:
        await way.connect(path=path)
    return getattr(refusal.value, "code", None) or str(refusal.value)


def test_a_gateway_is_let_in_like_any_machine_and_told_when_nobody_takes_its_devices(
    tmp_path, certificates
):
    """At a socket of its own, where the other connections are not to be had, nor this one at
    theirs. The key counts first."""
    ours, _ = certificates

    async def check():
        async with house(ours) as (p, gate):
            key = await let_in(p, gate, tmp_path)
            serial = tmp_path / "serial.sock"
            with another_machine(tmp_path) as paths:
                async with (
                    Machine(paths, key, serial),
                    Local(serial) as guard,
                    Local(paths.node_socket) as dsp,
                ):
                    await until(serial.exists)
                    assert await why(guard) == "unavailable", "the bridge is not there yet"
                    for way, path in ((guard, NODE_PATH), (guard, MEDIA_PATH), (dsp, SERIAL_PATH)):
                        assert await why(way, path) not in ("unavailable", "")
                    place = {"node_id": key.node_id}
                    await p.ask("nodes.change", {"admitted": False}, person=ALEX, places=place)
                    assert await why(guard) == "not_signed_in", "its key is void"

    run(check())


def test_serial_messages_go_through_unchanged_and_both_ends_go_together(tmp_path, certificates):
    ours, _ = certificates

    async def check():
        async with house(ours) as (p, gate), Bridge(p) as bridge:
            key = await let_in(p, gate, tmp_path)
            renamed = await p.ask(
                "nodes.change",
                {"name": "Größe: 1\u20442"},
                person=ALEX,
                places={"node_id": key.node_id},
            )
            assert renamed.status == 200, renamed.data
            serial = tmp_path / "serial.sock"
            with another_machine(tmp_path) as paths:
                async with Machine(paths, key, serial), Local(serial) as guard:
                    await until(serial.exists)
                    # As the guard does it: the largest that it sends, and the largest that it
                    # takes, with every value that a byte can have.
                    socket = await guard.connect(path=SERIAL_PATH)
                    assert bridge.said == [(key.node_id, quote("Größe: 1\u20442"))]
                    for size in (0, 1, 4108, 8192):
                        data = bytes(at % 256 for at in range(size))
                        await socket.send_bytes(data)
                        assert await socket.receive_bytes(timeout=5) == data
                    words = json.dumps({"type": "devices", "version": 1, "name": "Größe \u2028"})
                    await socket.send_str(words)
                    assert await socket.receive_str(timeout=5) == words
                    # The guard goes, and the app hears of it.
                    await socket.close()
                    await until(lambda: not bridge.there)
                    # A second connection takes the place of the first.
                    first = await guard.connect(path=SERIAL_PATH)
                    await until(lambda: len(bridge.there) == 1)
                    socket = await guard.connect(path=SERIAL_PATH)
                    assert await over(first)
                    await socket.send_str("still here")
                    assert await socket.receive_str(timeout=5) == "still here"
                    assert len(bridge.there) == 1
                    # The way is lost, and the guard hears of it: only then does its half minute
                    # begin, after which it lets go of the devices.
                    await gate.stop()
                    assert await over(socket)
                    assert await why(guard) == "unavailable"

    run(check())


def test_a_gateway_that_brings_serial_devices_only_is_shown_as_connected(tmp_path, certificates):
    ours, _ = certificates

    async def check():
        async with house(ours) as (p, gate), Bridge(p):
            key = await let_in(p, gate, tmp_path)

            async def shown():
                listed = (await p.ask("nodes.list", person=ALEX)).data["nodes"]
                (one,) = (node for node in listed if node["node_id"] == key.node_id)
                return one["state"], one["last_seen_at"]

            assert await shown() == ("offline", None)
            serial = tmp_path / "serial.sock"
            with another_machine(tmp_path) as paths:
                # Nothing for radios runs there, only the way to the platform.
                way = asyncio.create_task(uplink(paths, key, serial))
                async with Local(serial) as guard:
                    await until(serial.exists)
                    first = await guard.connect(path=SERIAL_PATH)
                    await until(lambda: p.controller.registry.has_serial(key.node_id))
                    state, before = await shown()
                    assert state == "online" and before
                    # The first one goes only after the second one is there.
                    second = await guard.connect(path=SERIAL_PATH)
                    assert await over(first)
                    assert (await shown())[0] == "online"
                    await second.close()
                    await until(lambda: not p.controller.registry.has_serial(key.node_id))
                    state, after = await shown()
                    assert state == "offline" and after >= before
                way.cancel()
                await asyncio.gather(way, return_exceptions=True)

    run(check())


async def over(socket: aiohttp.ClientWebSocketResponse) -> bool:
    ended = await socket.receive(timeout=5)
    return ended.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED)


@pytest.mark.parametrize("operation", ("nodes.change", "nodes.remove"))
@pytest.mark.parametrize("meanwhile", (False, True))
def test_a_gateway_that_is_shut_out_is_cut_off_at_once(
    tmp_path, certificates, operation, meanwhile
):
    """Also when it happens while it is still connecting."""
    ours, _ = certificates

    async def check():
        async with house(ours) as (p, gate), Bridge(p) as bridge:
            key = await let_in(p, gate, tmp_path)

            async def shut_out():
                body = {"admitted": False} if operation == "nodes.change" else None
                place = {"node_id": key.node_id}
                done = await p.ask(operation, body, person=ALEX, places=place)
                assert done.status in (200, 204), done.data

            async with Remote(key.url, key.authority, pinned=True) as way:
                if meanwhile:
                    bridge.before = shut_out
                    with pytest.raises(ContractError) as refused:
                        await way.connect(key.key, path=SERIAL_PATH)
                    assert refused.value.code == "node_not_admitted"
                else:
                    socket = await way.connect(key.key, path=SERIAL_PATH)
                    await until(lambda: bridge.there)
                    await shut_out()
                    assert await over(socket)
                await until(lambda: not bridge.there and not p.controller._gateways._ends)

    run(check())


def test_the_uplink_as_a_program(tmp_path, certificates):
    """With the libraries of the other machine. What it understands of the messages is nothing,
    and it says why there is no connection, each reason once."""
    ours, _ = certificates

    async def check():
        async with house(ours) as (p, gate):
            text = await invited(p, gate)
            file = tmp_path / "node.json"
            assert (await sdrctl_join(file, text))[0] == 0
            key = NodeKey.load(file)
            with another_machine(tmp_path) as paths:
                uplink = await asyncio.create_subprocess_exec(
                    *(NODE_PYTHON, "-m", "cookie_jar_sdr.uplink"),
                    stderr=asyncio.subprocess.PIPE,
                    env={
                        "PATH": os.environ["PATH"],
                        "PYTHONPATH": str(ROOT),
                        "SDR_RUN_DIR": str(paths.run),
                        "SDR_NODE_FILE": str(file),
                    },
                )
                await until(paths.node_socket.exists)
                async with Local(paths.node_socket) as way:

                    async def refused():
                        with pytest.raises(ContractError) as why:
                            await way.connect()
                        return why.value.code

                    assert await refused() == await refused() == "node_not_admitted"
                    place = {"node_id": key.node_id}
                    await p.ask("nodes.change", {"admitted": True}, person=ALEX, places=place)
                    async with Machine(paths) as machine, page(p, **PERSON) as one:
                        machine.plug()
                        radio = (await one.told(stream.RadioNow)).radio.device
                        assert radio.node_id == key.node_id
                        # Whoever talks through the uplink hears at once that the way is lost,
                        # and gets no other connection until there is one.
                        async with FakeNode(paths.node_socket) as other:
                            await gate.stop()
                            await until(lambda: other.cut_off)
                            assert await refused() == "unavailable"
                        uplink.send_signal(signal.SIGTERM)
                        _, said = await asyncio.wait_for(uplink.communicate(), 10)
                    assert uplink.returncode == 0
                    lines = said.decode()
                    assert lines.count("has not let this machine in") <= 1
                    assert lines.count("dsp is connected to the platform") >= 1
                    assert lines.count("dsp has no connection to the platform") == 2
                    assert "Traceback" not in lines and key.key not in lines

    run(check())


def test_a_wrong_clock_is_named(tmp_path, certificates):
    """A gateway without a battery for its clock starts somewhere in the past."""
    ours, _ = certificates

    async def check():
        async with house(ours, ours.expired) as (p, gate):
            code, _, err = await sdrctl_join(tmp_path / "node.json", await invited(p, gate))
            assert code == os.EX_TEMPFAIL
            assert "by the clock of this machine its certificate is not valid now" in err

    run(check())


def test_a_false_gate_learns_nothing(tmp_path, certificates):
    """Its certificate has the same name in it, and another key."""
    ours, false = certificates

    async def check():
        async with house(ours) as (p, gate):
            text = await invited(p, gate)
            port = gate.port
            await gate.stop()
            other = Gate(p.paths.run, false.alone)
            other.port = port
            async with other:
                code, _, err = await sdrctl_join(tmp_path / "node.json", text)
                assert code == 1
                assert "its certificate is not one of the expected authority" in err
            # The code was not used up, so it was not sent.
            async with gate:
                assert (await sdrctl_join(tmp_path / "node.json", text))[0] == 0

    run(check())


def test_the_gate_offers_a_machine_what_it_needs_and_nothing_else(certificates):
    ours, _ = certificates
    trust = ssl.create_default_context(cafile=str(ours.alone[0]))
    trust.check_hostname = False

    async def check():
        async with house(ours) as (p, gate):
            async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=trust)) as http:
                paced = 0

                async def code(method, path, **options):
                    nonlocal paced
                    while True:
                        async with http.request(method, gate.url + path, **options) as answer:
                            assert answer.headers["Server"] == "sdr"
                            found = json.loads(await answer.read())["error"]["code"]
                        if found != "too_many_requests":
                            return found
                        paced += 1
                        await asyncio.sleep(0.5)

                paths = {(one.method, one.path) for one in OPERATIONS.values()}
                paths |= {(one.method, one.path) for one in HOUSE_OPERATIONS.values()}
                paths -= {("POST", "/node/join")}
                for method, path in sorted(paths):
                    assert await code(method, API + path, headers=PERSON) == "not_found", path
                assert await code("GET", API + "/stream", headers=PERSON) == "not_found"
                for path in ("/", "/index.html", "/api", API):
                    assert await code("GET", path) == "not_found"
                wrong = {"code": "cje_" + "x" * 43, "software": "1", "machine": "m"}
                assert await code("POST", API + "/node/join", json=wrong) == "join_refused"
                assert await code("GET", API + NODE_PATH) == "not_signed_in"

                async def in_a_hurry():
                    while not paced:
                        await code("GET", "/")

                await asyncio.wait_for(asyncio.gather(*(in_a_hurry() for _ in range(4))), 20)

            # If the gate itself were taken over, the controller would answer it no more.
            async with CallClient(p.paths.gate_socket) as taken:
                for name in ("house.enter", "account.read", "enrolments.create", "local.status"):
                    answer = await taken.call(Call(operation=name))
                    assert answer.problem and answer.problem.code == "not_found", name
            assert {"nodes.join"} == controller_service._FOR_MACHINES

    run(check())


def test_the_gate_calls_nobody(certificates):
    """Its port is open, and from then on it can open none and call nobody."""
    ours, _ = certificates

    async def check():
        async with house(ours) as (_, gate):
            assert gate.process
            status = Path(f"/proc/{gate.process.pid}/status").read_text()
            fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
            assert fields["Seccomp_filters"] == "2"

    run(check())
    program = (
        "import socket; from cookie_jar_sdr.confine import only_sockets as only\n"
        "only(socket.AF_UNIX, socket.AF_INET); port = socket.create_server(('127.0.0.1', 0))\n"
        "only(socket.AF_UNIX); socket.socket(socket.AF_UNIX).close(); port.close()\n"
        "try: socket.socket(socket.AF_INET)\n"
        "except PermissionError: print('refused')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", program],
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout == "refused\n"


def test_one_address_leaves_room_for_the_others(certificates):
    ours, _ = certificates

    async def check():
        async with house(ours) as (_, gate):
            held = []

            async def still_open(connection):
                loop = asyncio.get_running_loop()
                with contextlib.suppress(TimeoutError, ConnectionError):
                    async with asyncio.timeout(0.05):
                        return await loop.sock_recv(connection, 1) != b""
                return True

            async def call():
                connection = socket.socket()
                connection.setblocking(False)
                await asyncio.get_running_loop().sock_connect(connection, ("127.0.0.1", gate.port))
                held.append(connection)
                await asyncio.sleep(0.01)
                return connection

            for _ in range(gate_service.MOST_FROM_ONE):
                assert await still_open(await call())
            assert not await still_open(await call())
            assert not await still_open(await call())
            assert sum("too many connections" in line for line in gate.lines) == 1
            held.pop(0).close()
            await asyncio.sleep(0.1)
            assert await still_open(await call())
            for connection in held:
                connection.close()

    run(check())


def test_whoever_calls_and_says_nothing_is_not_waited_for(certificates, monkeypatch):
    ours, _ = certificates
    monkeypatch.setattr(gate_service, "_HANDSHAKE_S", 0.3)

    async def check():
        trust = gate_service._trust(
            {
                "SDR_GATE_CERTIFICATE": str(ours.alone[0]),
                "SDR_GATE_KEY": str(ours.alone[1]),
            }
        )
        listener = socket.create_server(("127.0.0.1", 0))
        listener.setblocking(False)
        server = aiohttp.web.Server(lambda _: None)
        porch = gate_service.Porch(listener, server, trust)
        taking = asyncio.create_task(porch.take())
        reader, writer = await asyncio.open_connection(*listener.getsockname())
        await until(lambda: porch._all() == ["127.0.0.1"])
        assert await asyncio.wait_for(reader.read(), 3) == b""
        await until(lambda: porch._all() == [])
        # And one that speaks something else.
        _, other = await asyncio.open_connection(*listener.getsockname())
        other.write(b"GET / HTTP/1.1\r\n\r\n")
        await until(lambda: porch._all() == [])
        writer.close()
        other.close()
        taking.cancel()
        await asyncio.gather(taking, return_exceptions=True)
        await server.shutdown()
        listener.close()

    run(check())


def test_without_a_gate_nobody_is_invited():
    async def check():
        async with platform(in_house=True) as p:
            wish = {"name": "Shed", "url": "https://homeassistant.local:8444"}
            await p.ask("account.confirm", person=ALEX)
            made = await p.ask("enrolments.create", wish, person=ALEX)
            assert (made.status, made.code) == (409, "not_offered")

    run(check())


def test_a_certificate_that_is_known_by_its_key(certificates):
    """Only the one in the text counts, and one has to be there."""
    ours, false = certificates
    with pytest.raises(ContractError):
        Remote("https://127.0.0.1:1", "", pinned=True)

    async def check():
        async with house(ours) as (p, gate):
            invitation = from_text(await invited(p, gate))
            assert invitation.pinned
            assert invitation.authority == ours.alone[0].read_text()
            for authority, pinned in (
                (false.alone[0].read_text(), True),
                # Without that word the name counts as everywhere else.
                (invitation.authority, False),
            ):
                async with Remote(gate.url, authority, pinned=pinned) as way:
                    with pytest.raises(Unreachable, match="its certificate is not"):
                        await way.connect("cjn_" + "x" * 43)

    run(check())
