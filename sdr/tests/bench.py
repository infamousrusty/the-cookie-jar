"""The real services in one process, over real sockets, for the tests.

Nothing is replaced but the cost of the password hash, which would otherwise take
most of the time of the suite. ``test_passwords.py`` runs with the real cost.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import resource
import shutil
import ssl
import subprocess
import tempfile
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self
from urllib.parse import quote

import aiohttp
import export_sdr_schemas as export
from aiohttp import WSMsgType, web

from cookie_jar_sdr.agent.service import Agent
from cookie_jar_sdr.api.console import Console
from cookie_jar_sdr.api.door import NAME_HEADER, PERSON_HEADER
from cookie_jar_sdr.api.guard import COOKIE, Pace
from cookie_jar_sdr.api.service import BASE, Api
from cookie_jar_sdr.controller import passwords
from cookie_jar_sdr.controller.service import Controller
from cookie_jar_sdr.decoders.service import decode_as
from cookie_jar_sdr.dsp.service import relay
from cookie_jar_sdr.interface import OPERATIONS
from cookie_jar_sdr.interface.operations import HOUSE_OPERATIONS
from cookie_jar_sdr.kinds import KINDS
from cookie_jar_sdr.link import Call, CallClient
from cookie_jar_sdr.link.joining import NodeKey
from cookie_jar_sdr.link.nodes import DOWN, KEY_HEADER, NODE_PATH, Report, write
from cookie_jar_sdr.link.scans import SCAN_DOWN, SCANNER_PATH
from cookie_jar_sdr.link.ways import Local
from cookie_jar_sdr.link.wire import Wire
from cookie_jar_sdr.runtime import Paths
from cookie_jar_sdr.scanner.service import scan
from cookie_jar_sdr.uplink.service import relay as uplink

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "correct horse battery staple"
#: Where the files of the console are, as in the image.
CONSOLE = (ROOT / "console", ROOT.parent / "bridge" / "biscuit_bridge" / "webui_app" / "static")
passwords._NOW = (4, 8, 1)


@contextlib.contextmanager
def full_disk() -> Iterator[None]:
    """No file of this process can become longer than eight pages.

    That is the length of the index of the log that SQLite keeps, which a full disk
    would have room for as well, because it is there already. A little more, and it
    depends on how long the log is at this moment whether one more record still fits.
    """
    limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (32_768, limit[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, limit)


def run(work: Coroutine[Any, Any, None], patience_s: float = 60) -> None:
    async def limited() -> None:
        await asyncio.wait_for(work, patience_s)
        # Playwright sends a last word without waiting for it. It has to have begun, or
        # Python complains, in whatever test comes next, that nobody waited for it.
        await asyncio.sleep(0)

    asyncio.run(limited())


class Answered:
    """What came back over HTTP."""

    def __init__(self, status: int, headers: Any, cookie: str | None, data: Any) -> None:
        self.status, self.headers, self.cookie, self.data = status, headers, cookie, data

    @property
    def code(self) -> str | None:
        """The error code of a refusal. A record can have a field of the same name."""
        return self.data["error"]["code"] if self.status >= 400 else None


class Platform:
    """Controller and api, with the address of the api."""

    def __init__(
        self,
        folder: Path,
        authority: Path | None = None,
        console: Console | None = None,
        *,
        in_house: bool = False,
    ) -> None:
        self.authority = authority
        #: Whether it lies inside the app of Home Assistant.
        self.in_house = in_house
        self.console = console
        self.paths = Paths(state=folder / "state", run=folder / "run")
        decoders = (f"decoder-{kind}" for kind in KINDS)
        for name in (
            *("controller", "local", "api", "node", "agent", "scanner", "gate", "serial"),
            "mqtt",
            *decoders,
        ):
            (self.paths.run / name).mkdir(parents=True, exist_ok=True)
        self.controller = self._controller()
        self.pace = Pace(burst=100_000)
        self.address = ""
        self._http: aiohttp.ClientSession | None = None
        self._runner: web.AppRunner | None = None
        self.link = CallClient(self.paths.controller_socket)
        self.nodes = Local(self.paths.controller_socket)
        self.local = CallClient(self.paths.local_socket)

    def _controller(self) -> Controller:
        return Controller(self.paths, self.authority, in_house=self.in_house, with_broker=True)

    async def start(self) -> None:
        await self.controller.start()
        await self.link.__aenter__()
        await self.local.__aenter__()
        api = Api(
            self.link,
            self.nodes,
            front_uid=os.getuid() if self.in_house else None,
            in_house=self.in_house,
            pace=self.pace,
            console=self.console,
        )
        self._runner = api.runner()
        await self._runner.setup()
        way: aiohttp.BaseConnector | None = None
        if self.in_house:
            path = str(self.paths.api_socket)
            await web.UnixSite(self._runner, path).start()
            self.address, way = "http://sdr", aiohttp.UnixConnector(path)
        else:
            await web.TCPSite(self._runner, "127.0.0.1", 0).start()
            self.address = "http://{}:{}".format(*self._runner.addresses[0])
        self._http = aiohttp.ClientSession(connector=way, cookie_jar=aiohttp.DummyCookieJar())

    async def stop(self) -> None:
        assert self._http and self._runner
        await self._http.close()
        await self._runner.cleanup()
        await self.nodes.__aexit__()
        await self.link.__aexit__()
        await self.local.__aexit__()
        await self.controller.stop()

    @property
    def http(self) -> aiohttp.ClientSession:
        assert self._http
        return self._http

    async def restart_controller(self) -> None:
        """A new controller on the same folder, as after a new start."""
        await self.controller.stop()
        self.controller = self._controller()
        await self.controller.start()

    async def raw(self, method: str, path: str, **options: Any) -> Answered:
        assert self._http
        async with self._http.request(method, self.address + BASE + path, **options) as response:
            raw = await response.read()
            is_json = response.content_type == "application/json"
            data = (await response.json() if is_json else raw.decode()) if raw else None
            morsel = response.cookies.get(COOKIE)
            return Answered(response.status, response.headers, morsel and morsel.value, data)

    async def bytes(self, data: bytes, patience_s: float = 5) -> bytes:
        """Whatever comes back for these bytes until the connection ends."""
        host, port = self.address.removeprefix("http://").split(":")
        reader, writer = await asyncio.open_connection(host, int(port))
        writer.write(data)
        got = b""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(patience_s):
                while part := await reader.read(65536):
                    got += part
        writer.close()
        return got

    async def ask(
        self,
        name: str,
        body: Any = None,
        *,
        cookie: str | None = None,
        token: str | None = None,
        places: dict[str, str] | None = None,
        query: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        person: tuple[str, str] | None = None,
    ) -> Answered:
        """One operation as the console would send it. ``person`` is an id and a name, as the
        app of Home Assistant gives them."""
        operation = (HOUSE_OPERATIONS if self.in_house else OPERATIONS)[name]
        sent = {"Origin": self.address, **(headers or {})}
        if cookie:
            sent["Cookie"] = f"{COOKIE}={cookie}"
        if token:
            sent["Authorization"] = f"Bearer {token}"
        if person:
            sent[PERSON_HEADER], sent[NAME_HEADER] = person[0], quote(person[1])
        path = operation.path.format(**(places or {}))
        answered = await self.raw(
            operation.method, path, json=body, params=query, headers=sent, allow_redirects=False
        )
        if answered.code is not None:
            # The published interface names every refusal that a client can meet.
            assert answered.code in export.refusals(operation), (name, answered.code)
        elif operation.gives is None:
            assert (answered.status, answered.data) == (204, None)
        return answered

    async def administrator(self, name: str = "alex", password: str = PASSWORD) -> str:
        """An administrator, made on the machine and signed in. Returns the cookie."""
        made = await self.local.call(
            Call(operation="local.administrator", body={"name": name, "password": password})
        )
        assert made.problem is None, made.problem
        return await self.sign_in(name, password)

    async def sign_in(self, name: str, password: str = PASSWORD) -> str:
        answered = await self.ask("account.sign_in", {"name": name, "password": password})
        assert answered.status == 200, answered.data
        assert answered.cookie
        return answered.cookie

    async def person(self, admin: str, name: str, role: str) -> str:
        """Somebody with this role, signed in."""
        made = await self.ask(
            "users.create", {"name": name, "password": PASSWORD, "role": role}, cookie=admin
        )
        assert made.status == 200, made.data
        return await self.sign_in(name)

    async def log(self, admin: str) -> list[dict[str, Any]]:
        """The audit log, newest first."""
        events: list[dict[str, Any]] = (await self.ask("audit.list", cookie=admin)).data["events"]
        return events


class PlayedSocket:
    """A WebSocket whose other end is the test."""

    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.incoming: asyncio.Queue[Any] = asyncio.Queue()
        self.reads = asyncio.Event()
        self.reads.set()
        self.closed = False

    async def send_str(self, text: Any) -> None:
        await self.reads.wait()
        if self.closed:
            raise ConnectionResetError
        self.sent.append(text)

    async def receive(self) -> Any:
        return await self.incoming.get()

    async def close(self) -> None:
        self.closed = True
        self.incoming.put_nowait(SimpleNamespace(type=WSMsgType.CLOSED, data=None))

    async def send_bytes(self, frame: bytes) -> None:
        await self.send_str(frame)

    def hear(self, *messages: Any) -> None:
        for message in messages:
            if isinstance(message, bytes):
                self.incoming.put_nowait(SimpleNamespace(type=WSMsgType.BINARY, data=message))
                continue
            text = message if isinstance(message, str) else write(message)
            self.incoming.put_nowait(SimpleNamespace(type=WSMsgType.TEXT, data=text))


class Deaf:
    """Stands where a relay has its signal processing, and does none."""

    def __init__(self) -> None:
        self.gone: list[str] = []

    def heard(self, agent: str, report: Report) -> Report:
        return report

    def agent_gone(self, agent: str) -> None:
        self.gone.append(agent)


class FakeNode:
    """A program that speaks for a node, and says whatever the test wants."""

    path, incoming, kind = NODE_PATH, DOWN, Wire

    def __init__(self, path: Path, key: str | None = None) -> None:
        self._way = Local(path)
        #: Of a machine that has joined. ``path`` is then the socket for the api.
        self._headers = {} if key is None else {KEY_HEADER: key}
        self.heard: list[Any] = []
        self.wire: Wire[Any] | None = None
        self._tasks: list[asyncio.Task[Any]] = []

    async def __aenter__(self) -> Self:
        await self._way.__aenter__()
        self.socket = await self._way.connect(self._headers, path=self.path)
        self.wire = self.kind(self.socket, self.incoming, "the controller")
        self._tasks = [
            asyncio.create_task(self.wire.write_until_over()),
            asyncio.create_task(self._listen(self.wire)),
        ]
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self.wire
        self.wire.end()
        await asyncio.gather(*self._tasks)
        await self._way.__aexit__()

    async def _listen(self, wire: Wire[Any]) -> None:
        while (message := await wire.receive()) is not None:
            self.heard.append(message)

    @property
    def cut_off(self) -> bool:
        return self._tasks[1].done()

    def say(self, *messages: Any) -> None:
        assert self.wire
        for message in messages:
            self.wire.send(message)

    def got[M](self, kind: type[M]) -> list[M]:
        return [message for message in self.heard if isinstance(message, kind)]


class Seeing(Wire[Any]):
    """A connection on which frames may come as well."""

    def _frame_came(self, raw: bytes) -> None:
        pass


class FakeScanner(FakeNode):
    """The same for the scanner. It gets the spectra that it asks for."""

    path, incoming, kind = SCANNER_PATH, SCAN_DOWN, Seeing


class Machine:
    """Agent and dsp of one machine, with a folder of simulated radios. With a key it is a
    machine that has joined a platform, and has an uplink too."""

    def __init__(
        self, paths: Paths, key: NodeKey | None = None, serial: Path | None = None
    ) -> None:
        self.paths = paths
        self.key = key
        self.serial = serial
        self.folder = paths.run / "radios"
        self.folder.mkdir(exist_ok=True)
        self.environment = {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT),
            "SDR_DRIVERS": "simulated",
            "SDR_SIMULATED": str(self.folder),
        }
        self.agent: Agent | None = None
        self.relay: asyncio.Task[None] | None = None
        #: The kinds of decoders that may come to this machine, and what they are.
        self.decoders: tuple[str, ...] = ()
        self._decoding: list[asyncio.Task[None]] = []
        #: The way to the platform, if this machine has joined one.
        self.uplink: asyncio.Task[None] | None = None

    def plug(self, name: str = "one", **description: Any) -> None:
        """Connect a radio. It is there at once and whole."""
        fresh = self.folder / f".{name}"
        fresh.write_text(json.dumps({"serial": name, **description}), "utf-8")
        fresh.replace(self.folder / f"{name}.json")

    def unplug(self, name: str = "one") -> None:
        (self.folder / f"{name}.json").unlink()

    async def start_agent(self) -> None:
        self.agent = Agent(self.paths, "agent", self.environment)
        await self.agent.start()

    async def stop_agent(self) -> None:
        if self.agent is not None:
            await self.agent.stop()
            self.agent = None

    def start_relay(self) -> None:
        if self.key is not None:
            self.uplink = asyncio.create_task(uplink(self.paths, self.key, self.serial))
        self.relay = asyncio.create_task(relay(self.paths, ("agent",), self.decoders))

    def start_decoder(self, kind: str) -> None:
        """Its programs are those on the path."""
        self._decoding.append(asyncio.create_task(decode_as(self.paths, kind)))

    async def stop_decoders(self) -> None:
        some, self._decoding = self._decoding, []
        for one in some:
            one.cancel()
        await asyncio.gather(*some, return_exceptions=True)

    async def stop_relay(self) -> None:
        for one in filter(None, (self.relay, self.uplink)):
            one.cancel()
            await asyncio.gather(one, return_exceptions=True)
        self.relay = self.uplink = None

    async def __aenter__(self) -> Machine:
        await self.start_agent()
        self.start_relay()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop_decoders()
        await self.stop_relay()
        await self.stop_agent()


class Searching:
    """The scanner of a platform, which can be stopped and started again."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(scan(self._paths))

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def __aenter__(self) -> Searching:
        self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()


class Certificates:
    """An authority of one's own, and a server on this machine that it vouches for."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir()
        self.authority, own_key = folder / "ca.pem", folder / "ca.key"
        self.server, self.key = folder / "server.pem", folder / "server.key"
        self._make(own_key, self.authority, "Test", "CA:TRUE", "keyUsage=critical,keyCertSign")
        self._make(
            *(self.key, self.server, "localhost", "CA:FALSE", "subjectAltName=DNS:localhost"),
            *("-CA", str(self.authority), "-CAkey", str(own_key)),
        )

    @property
    def alone(self) -> tuple[Path, Path]:
        """A certificate that vouches for nothing but itself, as the app makes it, and its key."""
        key, out = self.key.with_name("alone.key"), self.key.with_name("alone.pem")
        if not out.exists():
            self._make(key, out, "The Cookie Jar", "CA:FALSE", "extendedKeyUsage=serverAuth")
        return out, key

    @property
    def expired(self) -> tuple[Path, Path]:
        """The same, valid until yesterday."""
        (made, key), out = self.alone, self.key.with_name("expired.pem")
        subprocess.run(
            [
                *("openssl", "x509", "-in", str(made), "-signkey", str(key)),
                *("-days", "-1", "-out", str(out)),
            ],
            check=True,
            capture_output=True,
        )
        return out, key

    @staticmethod
    def _make(key: Path, out: Path, name: str, basic: str, more: str, *signed_by: str) -> None:
        subprocess.run(
            [
                *("openssl", "req", "-x509", "-newkey", "ec", "-nodes", "-days", "2"),
                *("-pkeyopt", "ec_paramgen_curve:P-256", "-keyout", str(key), "-out", str(out)),
                *("-subj", f"/CN={name}", "-addext", f"basicConstraints=critical,{basic}"),
                *("-addext", more, *signed_by),
            ],
            check=True,
            capture_output=True,
        )


class Front:
    """In front of the api as ``web`` will be: it ends the encryption."""

    def __init__(self, target: str, certificates: Certificates) -> None:
        host, port = target.removeprefix("http://").split(":")
        self._target = host, int(port)
        self._certificates = certificates
        self._open: set[asyncio.Task[None]] = set()
        self._server: asyncio.Server | None = None
        self.url = ""
        #: Everything that anybody has sent here.
        self.heard: list[bytes] = []
        #: How long everything is under way, in both directions.
        self.delay_s = 0.0
        self._dead: set[asyncio.Task[None]] = set()

    async def __aenter__(self) -> Front:
        trust = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        trust.load_cert_chain(self._certificates.server, self._certificates.key)
        self._server = await asyncio.start_server(self._take, "127.0.0.1", 0, ssl=trust)
        self.url = f"https://localhost:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self._server
        self._server.close()
        await self.cut()

    async def cut(self) -> None:
        """Break every connection, as a router that starts again."""
        for one in self._open:
            one.cancel()
        await asyncio.gather(*self._open, return_exceptions=True)

    def swallow(self) -> None:
        """What is open now carries nothing any more, and nobody is told, as when a
        router has forgotten about it. New connections work."""
        self._dead |= self._open

    async def _copy(
        self,
        source: asyncio.StreamReader,
        sink: asyncio.StreamWriter,
        whole: asyncio.Task[None],
        *,
        note: bool,
    ) -> None:
        now = asyncio.get_running_loop().time
        # A long line is not a narrow one: much can be under way at the same time.
        under_way: asyncio.Queue[tuple[float, bytes]] = asyncio.Queue(256)

        async def arrive() -> None:
            while True:
                due, data = await under_way.get()
                await asyncio.sleep(due - now())
                if not data:
                    return
                sink.write(data)
                await sink.drain()

        async def leave() -> None:
            data = b"-"
            while data:
                data = await source.read(65536)
                if whole in self._dead:
                    continue
                if note:
                    self.heard.append(data)
                await under_way.put((now() + self.delay_s, data))

        try:
            async with asyncio.TaskGroup() as both:
                both.create_task(leave())
                both.create_task(arrive())
        except* ConnectionError:
            pass
        sink.close()

    async def _take(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        this = asyncio.current_task()
        assert this
        self._open.add(this)
        inner_reader, inner_writer = await asyncio.open_connection(*self._target)
        try:
            await asyncio.gather(
                self._copy(reader, inner_writer, this, note=True),
                self._copy(inner_reader, writer, this, note=False),
            )
        finally:
            for end in (writer, inner_writer):
                end.close()
                with contextlib.suppress(OSError):
                    await end.wait_closed()
            self._open.discard(this)


async def until(what: Callable[[], Any], patience_s: float = 10.0) -> Any:
    """Wait until this is true, and give what it was."""
    end = asyncio.get_running_loop().time() + patience_s
    while True:
        found = what()
        if inspect.isawaitable(found):
            found = await found
        if found:
            return found
        assert asyncio.get_running_loop().time() < end, "it did not happen in time"
        await asyncio.sleep(0.02)


@contextlib.asynccontextmanager
async def platform(
    authority: Path | None = None, console: Console | None = None, *, in_house: bool = False
) -> AsyncIterator[Platform]:
    # The path of a Unix socket has 107 characters at most, and the folders that
    # pytest makes can be longer.
    folder = Path(tempfile.mkdtemp(prefix="sdr-"))
    services = Platform(folder, authority, console, in_house=in_house)
    try:
        await services.start()
        yield services
    finally:
        await services.stop()
        shutil.rmtree(folder)
