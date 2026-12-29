"""The serial devices of gateways, each one a link like any other (ADR-0083).

A gateway is a machine of its own with USB ports. It keeps one connection to this app, which
the radio platform lets in and hands on to the socket here. Over it the gateway says which
devices it has, and passes the bytes of those that are open
(``docs/gateway/serial-messages.md``). It decides itself what a device may be sent.

* **Only the controller of the radio platform may call.** The kernel says who it is.
* **A gateway is a stranger.** What it says has limits, and a message that cannot be read
  ends the connection.
* **A device is opened for commands and never for anything.** With it go the lines that end
  its scan, so that the gateway stops it when this app is gone.
* **A link outlives its connection** for as long as the gateway keeps the device: it goes on
  where it was. Where bytes are missing it ends, because a line with a gap in it is a wrong one.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import socket
import stat
import struct
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final
from urllib.parse import unquote

from aiohttp import WSCloseCode, WSMsgType, web

from .debug_log import Said
from .transports.link import IDLE_S, READ_SIZE, ByteLink, LinkLost, LinkOpener

log = logging.getLogger("biscuit_bridge.gateways")

PATH: Final = "/node/serial"
ID_HEADER: Final = "X-Gateway-Id"
NAME_HEADER: Final = "X-Gateway-Name"
#: The user of the radio platform's controller in the app's image.
CONTROLLER: Final = 7102
VERSION: Final = 1
#: In front of what a device said: its stream, and the number of the first byte.
SAID: Final = struct.Struct(">IQ")
#: In front of what a device is told: its stream, and the number of the request.
TOLD: Final = struct.Struct(">II")

#: What ends the scan of each firmware, for the gateway to say when nobody here can. A line of
#: these does no harm to a board that is not scanning.
STOPS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "ghostesp": ("stop", "wdstream stop"),
        "marauder": ("stopscan",),
        "evil_m5": ("home",),
        "sniffer802154": ("sleep",),
        "listener": ("lines off",),
    }
)

_NODE: Final = re.compile(r"n_[0-9A-HJKMNP-TV-Z]{26}")
_DEVICE: Final = re.compile(r"[0-9a-f]{16}")
_USB: Final = re.compile(r"[0-9a-f]{4}")
_PLACE: Final = re.compile(rf"({_NODE.pattern})/({_DEVICE.pattern})")

_LARGEST_MESSAGE: Final = 64 * 1024
_MOST_DEVICES: Final = 64
_MOST_MACHINES: Final = 16
_TEXT_CHARS: Final = 64
_HEARTBEAT_S: Final = 10.0
_SEND_S: Final = 5.0
#: The gateway tries for five seconds, one device after the other.
_ANSWER_S: Final = 15.0
#: Longer than the boards take to stop when the app ends (``boards._LAST_STOP_S``).
_LAST_S: Final = 2.0
#: As long as the gateway keeps a device for an app that is away.
AWAY_S: Final = 30.0
#: What nobody here has read yet. The gateway keeps no more than that either.
_MOST_UNREAD: Final = 1024 * 1024

# What a refusal of the gateway means for a link that is to be opened (``link.CAUSES``).
_CAUSES: Final = {"not_there": "not_there", "in_use": "in_use"}


class _Garbled(Exception):
    """The other side does not speak this protocol. The connection ends."""


@dataclass(frozen=True, slots=True)
class SerialDevice:
    """A device that its owner has admitted at the gateway."""

    id: str
    vendor: str
    product: str
    name: str


@dataclass(frozen=True, slots=True)
class Machine:
    """A gateway that is connected, and what it has."""

    id: str
    name: str
    devices: tuple[SerialDevice, ...]


def locator(machine: Machine, device: SerialDevice) -> str:
    """Where the device is, for as long as the gateway has joined (``registry.Endpoint``)."""
    return f"{machine.id}/{device.id}"


def is_locator(text: str) -> bool:
    return _PLACE.fullmatch(text) is not None


class Gateways:
    """The gateways that are connected, and the links to their devices."""

    def __init__(self, socket_path: Path, *, away: float = AWAY_S, idle: float = IDLE_S) -> None:
        self._path = socket_path
        self.away = away
        self.idle = idle
        self._machines: dict[str, _Connection] = {}
        #: The links whose connection is lost, by the machine and the number of their stream.
        self._waiting: dict[tuple[str, int], _GatewayLink] = {}

    async def run(self) -> None:
        """Let gateways in, until cancelled."""
        app = web.Application()
        app.router.add_get(PATH, self._serve)
        runner = web.AppRunner(app, access_log=None, handle_signals=False, shutdown_timeout=1.0)
        await runner.setup()
        try:
            await web.SockSite(runner, _listen(self._path)).start()
            await asyncio.Event().wait()
        finally:
            # The app ends, and its boards are told to stop at this very moment.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_LAST_S):
                    while any(connection.in_use for connection in self._machines.values()):
                        await asyncio.sleep(0.02)
            for connection in list(self._machines.values()):
                await connection.end()
            await runner.cleanup()

    def machines(self) -> list[Machine]:
        return [
            Machine(one.node, one.name, tuple(one.devices.values()))
            for one in self._machines.values()
        ]

    def opener(self, where: str, stops: Sequence[str] = ()) -> LinkOpener:
        """An opener for a device, by its :func:`locator`."""
        place = _PLACE.fullmatch(where)
        if place is None:
            raise ValueError("no such place")
        node, device = place[1], place[2]

        async def _open() -> ByteLink:
            connection = self._machines.get(node)
            if connection is None:
                raise LinkLost("gateway_away")
            link = _GatewayLink(self, node, device, tuple(stops))
            try:
                await connection.open(link)
            except BaseException:
                await link.close()  # it may have been opened all the same
                raise
            return link

        return _open

    # -- the connections ---------------------------------------------------------

    async def _serve(self, request: web.Request) -> web.StreamResponse:
        if _caller(request) != _expected_caller():
            log.warning("a stranger at the socket for gateways was turned away")
            raise web.HTTPForbidden
        node = _one_line(request.headers.get(ID_HEADER, ""))
        if not _NODE.fullmatch(node):
            raise web.HTTPBadRequest
        old = self._machines.get(node)
        if old is None and len(self._machines) >= _MOST_MACHINES:
            raise web.HTTPServiceUnavailable
        name = _text(unquote(request.headers.get(NAME_HEADER, ""))) or "Gateway"
        # The heartbeat finds out when the other side is gone without a word.
        ws = web.WebSocketResponse(
            heartbeat=_HEARTBEAT_S, max_msg_size=_LARGEST_MESSAGE, compress=False
        )
        connection = _Connection(self, ws, node, name)
        # The newest one counts. The one before is what a broken line has left behind.
        self._machines[node] = connection
        if old is not None:
            await old.end()
        try:
            await ws.prepare(request)
            log.info("the gateway %s is connected", node)
            await connection.serve()
        finally:
            if self._machines.get(node) is connection:
                del self._machines[node]
            await connection.end()
            log.info("the gateway %s is gone", node)
        return ws

    # -- links between two connections -------------------------------------------

    def leave(self, link: _GatewayLink) -> None:
        """Its connection is lost. It may go on with the next one."""
        self._waiting[link.node, link.stream] = link
        if (there := self._machines.get(link.node)) is not None and there.ready:
            there.go_on(link)

    def left(self, node: str) -> list[_GatewayLink]:
        return [link for (at, _), link in self._waiting.items() if at == node]

    def forget(self, link: _GatewayLink) -> None:
        if self._waiting.get((link.node, link.stream)) is link:
            del self._waiting[link.node, link.stream]


class _Connection:
    """One gateway, for as long as its connection lasts."""

    def __init__(self, home: Gateways, ws: web.WebSocketResponse, node: str, name: str) -> None:
        self.node = node
        self.name = name
        self.devices: dict[str, SerialDevice] = {}
        #: Whether it has said what it has, which is the first thing that it says.
        self.ready = False
        self._home = home
        self._ws = ws
        self._streams: dict[int, _GatewayLink] = {}
        #: Who waits for the answer to a request. A link only where a device is to be opened.
        self._asked: dict[int, tuple[asyncio.Future[None], _GatewayLink | None]] = {}
        self._last = 0
        self._over = False
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def in_use(self) -> bool:
        return bool(self._streams)

    async def serve(self) -> None:
        try:
            async for message in self._ws:
                if message.type is WSMsgType.BINARY:
                    self._said(message.data)
                elif message.type is WSMsgType.TEXT:
                    self._heard(message.data)
        except _Garbled as what:
            log.warning("the gateway %s sent what cannot be read (%s)", self.node, what)
            await self._ws.close(code=WSCloseCode.POLICY_VIOLATION)

    async def end(self) -> None:
        """Idempotent. Whatever is open may go on with another connection."""
        if self._over:
            return
        self._over = True
        for future, _ in self._asked.values():
            if not future.done():
                future.set_exception(LinkLost("gateway_away"))
        self._asked.clear()
        streams, self._streams = self._streams, {}
        for link in streams.values():
            link.lost()
        for task in self._tasks:
            task.cancel()
        with contextlib.suppress(Exception):
            async with asyncio.timeout(1.0):
                await self._ws.close()

    # -- what this app wants -----------------------------------------------------

    async def open(self, link: _GatewayLink) -> None:
        """Take the device of a link, or go on with the stream that it had."""
        again = f"again, stream {link.stream} from byte {link.at}" if link.stream >= 0 else "anew"
        log.debug("asking the gateway %s for the device %s, %s", self.node, link.named, Said(again))
        message: dict[str, Any] = {"type": "open", "device": link.device, "mode": "commands"}
        if link.stops:
            message["stops"] = list(link.stops)
        if link.stream >= 0:
            message |= {"stream": link.stream, "next": link.at}
        await self._ask(message, link)

    async def write(self, stream: int, data: bytes) -> None:
        request, answer = self._request(None)
        await self._answered(request, answer, TOLD.pack(stream, request) + data)

    async def close(self, link: _GatewayLink) -> None:
        """Let go of a device. The gateway does one thing after the other, so whoever opens it
        next need not wait for the answer."""
        if self._streams.get(link.stream) is link:
            del self._streams[link.stream]
            await self._let_go(link.stream)

    async def _let_go(self, stream: int) -> None:
        self._last += 1
        await self._send(json.dumps({"type": "close", "request": self._last, "stream": stream}))

    def go_on(self, link: _GatewayLink) -> None:
        """With a link that another connection has left behind."""

        async def _again() -> None:
            try:
                await self.open(link)
            except (LinkLost, TimeoutError):
                # Lost once more: then the next connection may have it. Refused: it is over.
                if not self._over:
                    link.over("gateway_away")

        task = asyncio.create_task(_again())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _ask(self, message: dict[str, Any], link: _GatewayLink) -> None:
        request, answer = self._request(link)
        await self._answered(request, answer, json.dumps(message | {"request": request}))

    def _request(self, link: _GatewayLink | None) -> tuple[int, asyncio.Future[None]]:
        if self._over:
            raise LinkLost("gateway_away")
        self._last += 1
        answer: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._asked[self._last] = answer, link
        return self._last, answer

    async def _answered(
        self, request: int, answer: asyncio.Future[None], message: str | bytes
    ) -> None:
        try:
            await self._send(message)
            async with asyncio.timeout(_ANSWER_S):
                await answer
        finally:
            # An answer that comes after this belongs to nobody any more.
            self._asked.pop(request, None)
            if answer.done() and not answer.cancelled():
                answer.exception()  # so that nobody is told of it later

    async def _send(self, message: str | bytes) -> None:
        try:
            async with asyncio.timeout(_SEND_S):
                if isinstance(message, str):
                    await self._ws.send_str(message)
                else:
                    await self._ws.send_bytes(message)
        except (ConnectionError, RuntimeError, TimeoutError):
            raise LinkLost("gateway_away") from None

    # -- what the gateway says ---------------------------------------------------

    def _said(self, message: bytes) -> None:
        """Something that a device said."""
        if not SAID.size < len(message) <= SAID.size + READ_SIZE:
            raise _Garbled("length")
        stream, at = SAID.unpack_from(message)
        link = self._streams.get(stream)
        # Nobody's: it was on its way when the device was let go.
        if link is not None and not link.take(at, message[SAID.size :]):
            self._give_up(link)

    def _heard(self, text: str) -> None:
        try:
            message = json.loads(text)
        except (ValueError, RecursionError):
            raise _Garbled("json") from None
        if not isinstance(message, dict):
            raise _Garbled("json")
        match message.get("type"):
            case "devices":
                self._have(message)
            case "opened":
                self._opened(message)
            case "written":
                self._settle(message, None)
            case "refused":
                self._refused(message)
            case "closed":
                stream, why = _whole(message, "stream"), _word(message)
                log.debug("the gateway %s closed stream %d (%s)", self.node, stream, Said(why))
                if (link := self._streams.pop(stream, None)) is not None:
                    link.over(why)
            case _:
                raise _Garbled("type")

    def _have(self, message: dict[str, Any]) -> None:
        if message.get("version") != VERSION:
            raise _Garbled("version")
        listed = message.get("devices")
        if not isinstance(listed, list) or len(listed) > _MOST_DEVICES:
            raise _Garbled("devices")
        self.devices = {one.id: one for one in map(_device, listed)}
        log.debug("the gateway %s has %d devices", self.node, len(self.devices))
        for one in self.devices.values():
            usb = Said(f"{one.vendor}:{one.product}")
            log.debug("the gateway %s has the device %s, USB %s", self.node, Said(one.id), usb)
        if not self.ready:
            self.ready = True
            for link in self._home.left(self.node):
                self.go_on(link)

    def _opened(self, message: dict[str, Any]) -> None:
        stream, at = _whole(message, "stream"), _whole(message, "next", 2**63)
        answer, link = self._asked.pop(_whole(message, "request"), (None, None))
        if answer is None or link is None or answer.done() or not link.begin(self, stream, at):
            # Whoever wanted it has given up, or bytes are missing.
            self._later(self._let_go(stream))
            if answer is not None and not answer.done():
                answer.set_exception(LinkLost("read_failed"))
            return
        log.debug("the device %s is open as stream %d, from byte %d", link.named, stream, at)
        # At once, because the first bytes may be right behind this.
        self._streams[stream] = link
        answer.set_result(None)

    def _refused(self, message: dict[str, Any]) -> None:
        why = _word(message)
        log.debug("the gateway %s refused a request (%s)", self.node, Said(why))
        if why in ("not_on_the_list", "not_a_stop"):
            # The two lists have to be the same (test_gateway_lines.py), so this is worth a word.
            log.warning("the gateway %s refused a line of this app (%s)", self.node, why)
        self._settle(message, LinkLost(_CAUSES.get(why, "gateway_busy")))

    def _settle(self, message: dict[str, Any], failure: LinkLost | None) -> None:
        answer, _ = self._asked.pop(_whole(message, "request"), (None, None))
        if answer is None or answer.done():
            return
        if failure is None:
            answer.set_result(None)
        else:
            answer.set_exception(failure)

    def _give_up(self, link: _GatewayLink) -> None:
        del self._streams[link.stream]
        self._later(self._let_go(link.stream))
        link.over("read_failed")

    def _later(self, work: Any) -> None:
        async def _quietly() -> None:
            with contextlib.suppress(LinkLost):
                await work

        task = asyncio.create_task(_quietly())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


class _GatewayLink:
    """One device in use, as a :class:`~biscuit_bridge.transports.link.ByteLink`."""

    def __init__(self, home: Gateways, node: str, device: str, stops: tuple[str, ...]) -> None:
        self.node = node
        self.device = device
        self.stops = stops
        self.named = Said(device)  # an id that the gateway made up
        #: What the gateway calls it, once it is open, and the number of the next byte.
        self.stream = -1
        self.at = 0
        self._home = home
        self._connection: _Connection | None = None
        self._unread = bytearray()
        self._why = ""
        self._news = asyncio.Event()
        #: Set while there is a connection, or when there will be none.
        self._settled = asyncio.Event()
        self._patience: asyncio.TimerHandle | None = None

    # -- for whoever uses it -----------------------------------------------------

    async def read(self) -> bytes:
        if not self._unread and not self._why:
            self._news.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._home.idle):
                    await self._news.wait()
        if self._unread:
            data = bytes(self._unread[:READ_SIZE])
            del self._unread[: len(data)]
            return data
        if self._why:
            raise LinkLost(self._why)
        return b""

    async def write(self, data: bytes) -> None:
        # Between two connections it waits, for as long as the caller likes to. What was on
        # its way when the connection was lost ends the link: nobody knows how far it got.
        await self._settled.wait()
        if self._why or self._connection is None:
            raise LinkLost(self._why or "gateway_away")
        await self._connection.write(self.stream, data)

    async def close(self) -> None:
        connection = self._connection
        self.over("closed")
        if connection is not None:
            with contextlib.suppress(LinkLost):
                await connection.close(self)

    # -- for the connection ------------------------------------------------------

    def begin(self, connection: _Connection, stream: int, at: int) -> bool:
        """It is open. Whether this is where it was."""
        if self._why or (self.stream >= 0 and (stream, at) != (self.stream, self.at)):
            self.over("read_failed")
            return False
        self._calm_down()
        self._home.forget(self)
        self.stream, self.at = stream, at
        self._connection = connection
        self._settled.set()
        return True

    def take(self, at: int, data: bytes) -> bool:
        """What the device said. Whether nothing is missing, and there is room."""
        if at != self.at:
            log.debug("%d bytes of the device %s are missing", at - self.at, self.named)
        if at != self.at or len(self._unread) + len(data) > _MOST_UNREAD:
            return False
        self.at += len(data)
        self._unread += data
        self._news.set()
        return True

    def lost(self) -> None:
        """The connection is gone, and the device is kept for a while."""
        if self._why:
            return
        log.debug("the device %s waits for its gateway to come back", self.named)
        self._connection = None
        self._settled.clear()
        self._patience = asyncio.get_running_loop().call_later(
            self._home.away, self.over, "gateway_away"
        )
        self._home.leave(self)

    def over(self, why: str) -> None:
        """For good."""
        if not self._why:
            log.debug("the link to the device %s is over (%s)", self.named, Said(why))
        self._why = self._why or why
        self._connection = None
        self._calm_down()
        self._home.forget(self)
        self._settled.set()
        self._news.set()

    def _calm_down(self) -> None:
        if self._patience is not None:
            self._patience.cancel()
            self._patience = None


# -- what is said ----------------------------------------------------------------


def _whole(message: dict[str, Any], name: str, most: int = 0xFFFFFFFF) -> int:
    value = message.get(name)
    if type(value) is not int or not 0 <= value <= most:
        raise _Garbled(name)
    return value


def _one_line(text: str) -> str:
    """What is logged stays one line. The patterns see to that already; this is the form in
    which code scanning recognises it."""
    return text.replace("\r", "").replace("\n", "")


def _word(message: dict[str, Any]) -> str:
    why = message.get("why")
    if not isinstance(why, str) or not re.fullmatch(r"[a-z_]{1,32}", why):
        raise _Garbled("why")
    return _one_line(why)


def _device(raw: object) -> SerialDevice:
    if not isinstance(raw, dict):
        raise _Garbled("device")
    found = raw.get("id")
    if not isinstance(found, str) or not _DEVICE.fullmatch(found):
        raise _Garbled("device")
    usb = [
        _one_line(one) if isinstance(one, str) and _USB.fullmatch(one) else ""
        for one in (raw.get("vendor"), raw.get("product"))
    ]
    return SerialDevice(_one_line(found), usb[0].upper(), usb[1].upper(), _text(raw.get("name")))


def _text(raw: object) -> str:
    """A name that somebody else chose: one line that can be shown."""
    if not isinstance(raw, str):
        return ""
    shown = "".join(ch for ch in raw if unicodedata.category(ch)[0] != "C")
    return shown.strip()[:_TEXT_CHARS]


# -- the socket ------------------------------------------------------------------


def _listen(path: Path) -> socket.socket:
    """Listen at ``path``, open to the owner and the group of its folder and to nobody else
    at any time. What an app that has ended left there is cleared away."""
    with contextlib.suppress(FileNotFoundError):
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise FileExistsError("there is something else in the place of the socket")
        path.unlink()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
    try:
        before = os.umask(0o117)
        try:
            listener.bind(str(path))
        finally:
            os.umask(before)
        listener.listen(16)
        listener.setblocking(False)
    except OSError:
        listener.close()
        raise
    return listener


_CREDENTIALS: Final = struct.Struct("3i")  # process, user, group


def _caller(request: web.Request) -> int | None:
    """The user of the program that called, as the kernel says it."""
    line = request.transport.get_extra_info("socket") if request.transport else None
    if line is None or line.family != socket.AF_UNIX:
        return None
    raw = line.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _CREDENTIALS.size)
    return int(_CREDENTIALS.unpack(raw)[1])


def _expected_caller() -> int:
    """The app runs as root, and there the controller has a user of its own. In a checkout all
    of them are whoever started them. This follows from who we are and is no switch."""
    return CONTROLLER if os.getuid() == 0 else os.getuid()
