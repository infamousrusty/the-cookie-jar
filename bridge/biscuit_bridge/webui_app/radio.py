"""The radio's part of the interface (ADR-0060).

The software radio runs beside the bridge, in processes of its own that have no network. This
is the one way to it: the interface passes on what an administrator asks, to a Unix socket
that lets in nobody but this app.

* **Who asks** is what Home Assistant says, by the headers of the Supervisor. What a browser
  puts into the headers for the radio does not get there: of its headers two are passed on.
* **What is asked** goes to the interface of the platform (``/api/v1/…``) and nowhere else,
  because a path from a browser has letters, digits and ``-``, ``_`` and ``/`` only. The
  platform checks each request as if it came from a stranger.
* **What comes back** is JSON or nothing. Of its headers the app keeps the one that says how
  long to wait, and the others stay here.
* **A recording** is a file. It goes through piece by piece, as sound or as an archive and as
  nothing else, whatever the platform calls it.
* **The stream** is a WebSocket, which can carry no header from a page. So the page asks for
  a ticket first, which is a request that changes something and has to have the header that
  no other site can send. It works once, for one person, for half a minute.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

import aiohttp
from aiohttp import web
from yarl import URL

from .. import audit
from ..access import REMOTE_USER_ID_HEADER
from ..radio_sticks import LOWEST_PORT, USUAL_PORT, PortTaken, Sticks
from ..receiver_admin import read_limited
from ..supervisor import ServiceUnavailable

log = logging.getLogger("biscuit_bridge.webui_app")

_BASE: Final = "http://radio/api/v1/"
_PATH: Final = re.compile(r"[A-Za-z0-9_-]{1,64}(/[A-Za-z0-9_-]{1,64}){0,5}\Z")
#: What may stand in a query (RFC 3986), and no more of it than any page here asks for.
_QUERY: Final = re.compile(r"[A-Za-z0-9._~%!$&'()*+,;=:@/?-]{0,2048}\Z")
_PERSON: Final = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_NAME_HEADERS: Final = ("X-Remote-User-Display-Name", "X-Remote-User-Name")
#: Where the Supervisor does not say who somebody is, all of them are the same person.
_SOMEBODY: Final = "home-assistant"
_TIMEOUT: Final = aiohttp.ClientTimeout(total=60, sock_connect=5)
#: An import of a whole catalogue, which the platform takes up to 8 MB of.
_LARGEST_REQUEST: Final = 9 * 1024 * 1024
_LARGEST_ANSWER: Final = 16 * 1024 * 1024
_LARGEST_FROM_A_PAGE: Final = 4096
#: What a recording can be, and what is said of it. A browser asks for parts of it, so that
#: somebody can listen from the middle.
_RECORDINGS: Final = frozenset({"audio/wav", "application/x-tar"})
_OF_A_PART: Final = ("Range", "If-Range")
_OF_A_FILE: Final = (
    *("Content-Type", "Content-Length", "Content-Range", "Content-Disposition"),
    *("Accept-Ranges", "ETag", "Last-Modified"),
)
_A_PIECE: Final = 64 * 1024
#: However long somebody takes to fetch one, the platform has to go on giving.
_FILE_TIMEOUT: Final = aiohttp.ClientTimeout(total=None, sock_connect=5, sock_read=60)
_LARGEST_CHOICE: Final = 1024
_TICKET_S: Final = 30.0
_MOST_TICKETS: Final = 64
#: Open pages. Each holds a connection to the platform, which has a limit for each person too.
_MOST_STREAMS: Final = 32
#: The radio's pages take the helpers of the interface from beside them.
_HELPERS: Final = 'export * from "../ui.js";\n'

_Check = Callable[[web.Request], web.Response | None]


def _person(request: web.Request) -> tuple[str, str]:
    """The id and the name of whoever is signed in to Home Assistant."""
    found = request.headers.get(REMOTE_USER_ID_HEADER, "")
    names = (request.headers.get(name, "").strip() for name in _NAME_HEADERS)
    return found if _PERSON.match(found) else _SOMEBODY, next(filter(None, names), "")[:200]


def _who(request: web.Request) -> str:
    """The id that Home Assistant gives a user, for the log, and never a name."""
    who = audit.user_id(request.headers.get(REMOTE_USER_ID_HEADER)) or "somebody"
    return who.replace("\r", "").replace("\n", "")


def _headers(request: web.Request) -> dict[str, str]:
    person, name = _person(request)
    # As it is written in an address, because a header has no letters beyond ASCII.
    return {"X-Sdr-Person": person, "X-Sdr-Name": quote(name, safe="", errors="replace")}


def _refused(status: int, code: str) -> web.Response:
    """In the form of a refusal of the platform, for its pages."""
    return web.json_response({"error": {"code": code, "detail": ""}}, status=status)


def _own(status: int, code: str) -> web.Response:
    """In the form of a refusal of the app, for the page that sets the radio up."""
    return web.json_response({"error": code}, status=status)


class Tickets:
    """For the stream: see above."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._given: dict[str, tuple[str, float]] = {}

    def give(self, person: str) -> str:
        now = self._clock()
        self._given = {one: held for one, held in self._given.items() if held[1] > now}
        while len(self._given) >= _MOST_TICKETS:
            del self._given[next(iter(self._given))]
        ticket = secrets.token_urlsafe(24)
        self._given[ticket] = person, now + _TICKET_S
        return ticket

    def take(self, ticket: str, person: str) -> bool:
        whose, until = self._given.pop(ticket, ("", 0.0))
        return whose == person and until > self._clock()


class Radio:
    """The routes. ``socket`` is empty where the radio is switched off."""

    def __init__(
        self, socket: str, pages: str, sticks: Sticks | None, *, machines: bool = False
    ) -> None:
        self._socket = socket
        self._pages = pages
        self._sticks = sticks
        #: Whether the gate for radios on other machines is open, and the port of the host that
        #: leads there. It stays the same until the app starts again.
        self._machines = machines
        self._port: int | None = None
        self._tickets = Tickets()
        self._line: aiohttp.ClientSession | None = None
        self._open = set[web.WebSocketResponse]()
        #: Whether the app is about to start again.
        self._leaving = False
        #: Another one after each start, so that a page sees that the app has started again.
        self._run = secrets.token_hex(8)

    @property
    def state(self) -> str:
        """``none`` where no radio is offered, as in a bridge without Home Assistant."""
        return "none" if self._sticks is None else "on" if self._socket else "off"

    def routes(self, not_admin: _Check) -> list[web.RouteDef | web.StaticDef]:
        def guarded(
            handler: Callable[[web.Request], Awaitable[web.StreamResponse]], *, pages: bool = False
        ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
            async def run(request: web.Request) -> web.StreamResponse:
                if (refused := not_admin(request)) is not None:
                    # The radio's own pages read a refusal as the platform writes one.
                    return _refused(403, "not_allowed") if pages else refused
                response = await handler(request)
                if not response.prepared:
                    response.headers.setdefault("Cache-Control", "no-store")
                return response

            return run

        routes: list[web.RouteDef | web.StaticDef] = [
            web.get("/api/radio", guarded(self._about)),
            web.post("/api/radio/use", guarded(self._use)),
            web.post("/api/radio/off", guarded(self._off)),
            web.post("/api/radio/gate/open", guarded(self._open_gate)),
            web.post("/api/radio/gate/close", guarded(self._close_gate)),
            web.post("/api/radio/ticket", guarded(self._ticket)),
            web.get("/api/radio/v1/stream", guarded(self._stream, pages=True)),
            web.get(
                "/api/radio/v1/{path:recordings/[A-Za-z0-9_-]{1,64}/file}",
                guarded(self._file, pages=True),
                allow_head=False,
            ),
            web.route("*", "/api/radio/v1/{path:.+}", guarded(self._ask, pages=True)),
        ]
        if self._pages and Path(self._pages).is_dir():
            routes += [
                web.get("/assets/radio/ui.js", self._helpers),
                web.static("/assets/radio", self._pages),
            ]
        return routes

    # --- the stick ---

    async def _about(self, _: web.Request) -> web.Response:
        about: dict[str, Any] = {"state": self.state, "leaving": self._leaving, "run": self._run}
        if self._sticks is not None:
            about |= await asyncio.to_thread(self._sticks.view)
            about["gate"] = {"open": self._machines, "port": await self._gate_port(self._sticks)}
        return web.json_response(about)

    async def _gate_port(self, sticks: Sticks) -> int | None:
        if self._machines and self._port is None:
            # Unknown is the same as none, and the next one who asks tries again.
            with contextlib.suppress(OSError, ServiceUnavailable):
                self._port = await asyncio.to_thread(sticks.gate_port)
        return self._port

    async def _use(self, request: web.Request) -> web.Response:
        """Start again with this stick."""
        place = (await self._choice(request)).get("place")
        if not isinstance(place, str):
            return _own(400, "bad_request")
        answer = await self._start_again(lambda sticks: sticks.use(place))
        if answer.status == 202:
            log.info(
                "the radio gets the stick in USB socket %s, chosen by %s",
                place.replace("\r", "").replace("\n", ""),
                _who(request),
            )
        return answer

    @staticmethod
    async def _choice(request: web.Request) -> dict[str, Any]:
        """What somebody has sent, or nothing."""
        try:
            sent = json.loads(await read_limited(request.content, _LARGEST_CHOICE))
        except (ValueError, RecursionError):
            return {}
        return sent if isinstance(sent, dict) else {}

    async def _open_gate(self, request: web.Request) -> web.Response:
        """Start again with a port for radios on other machines."""
        port = (await self._choice(request)).get("port", USUAL_PORT)
        if type(port) is not int or not LOWEST_PORT <= port <= 65535:
            return _own(400, "bad_request")
        answer = await self._start_again(lambda sticks: sticks.open_gate(port))
        if answer.status == 202:
            log.info("radios on other machines are let in, as %s has chosen", _who(request))
        return answer

    async def _close_gate(self, _: web.Request) -> web.Response:
        """Start again without it."""
        return await self._start_again(Sticks.close_gate)

    async def _off(self, _: web.Request) -> web.Response:
        """Start again without the radio."""
        return await self._start_again(Sticks.stop_using)

    async def _start_again(self, change: Callable[[Sticks], None]) -> web.Response:
        if self._sticks is None:
            return _own(404, "radio_not_offered")
        if self._leaving:
            return _own(409, "radio_changing")
        self._leaving = True
        try:
            await asyncio.to_thread(change, self._sticks)
        except LookupError:
            self._leaving = False
            return _own(404, "radio_stick_gone")
        except PortTaken:
            self._leaving = False
            return _own(409, "radio_port_taken")
        except (OSError, ServiceUnavailable) as err:
            self._leaving = False
            log.warning("the options for the radio were not changed: %s", err)
            return _own(503, "radio_not_changed")
        # The answer goes out first. Then the Supervisor ends this process.
        asyncio.get_running_loop().call_later(0.5, self._restart, self._sticks)
        return web.json_response({"leaving": True}, status=202)

    def _restart(self, sticks: Sticks) -> None:
        def ask() -> None:
            sticks.restart()
            # Still here: it was refused, and somebody can try again.
            self._leaving = False

        # Nobody waits for this thread, because an answer comes when all of the app has ended.
        threading.Thread(target=ask, daemon=True).start()

    # --- what the pages ask the platform ---

    def _session(self) -> aiohttp.ClientSession:
        if self._line is None:
            self._line = aiohttp.ClientSession(
                # The streams stay open and have their own limit: they must not take the
                # place of the requests.
                connector=aiohttp.UnixConnector(self._socket, limit=_MOST_STREAMS + 32),
                cookie_jar=aiohttp.DummyCookieJar(),
                timeout=_TIMEOUT,
                auto_decompress=False,
            )
        return self._line

    async def _ask(self, request: web.Request) -> web.StreamResponse:
        path = request.match_info["path"]
        if not self._socket or not _PATH.match(path):
            return _refused(404, "not_found")
        if (request.content_length or 0) > _LARGEST_REQUEST:
            return _refused(413, "too_large")
        headers = _headers(request)
        for name in ("Accept", "Content-Type"):
            if name in request.headers:
                headers[name] = request.headers[name]
        body = _Body(request) if request.can_read_body else None
        # As the browser wrote it, so that the platform reads what the app has let through.
        query = request.rel_url.raw_query_string
        if not _QUERY.match(query):
            return _refused(400, "bad_record")
        url = URL(_BASE + path + (f"?{query}" if query else ""), encoded=True)
        try:
            async with self._session().request(
                request.method,
                url,
                headers=headers,
                data=None if body is None else body.pieces(),
                allow_redirects=False,
            ) as answer:
                raw = await read_limited(answer.content, _LARGEST_ANSWER)
                status, wait = answer.status, answer.headers.get("Retry-After")
        except (_TooLarge, aiohttp.ClientError, TimeoutError, OSError):
            # What ends the body is told as a failure of the connection.
            if body is not None and body.too_large:
                return _refused(413, "too_large")
            return _refused(503, "unavailable")
        if len(raw) > _LARGEST_ANSWER:
            return _refused(502, "too_large")
        response = web.Response(status=status, body=raw or None)
        if raw:
            response.content_type = "application/json"
        if wait is not None and wait.isdecimal():
            response.headers["Retry-After"] = wait
        return response

    async def _file(self, request: web.Request) -> web.StreamResponse:
        """A recording, or a part of it, as it comes."""
        path = request.match_info["path"]
        if not self._socket or not _PATH.match(path):
            return _refused(404, "not_found")
        if request.rel_url.raw_query_string:
            return _refused(400, "bad_record")
        headers = _headers(request)
        for name in _OF_A_PART:
            if name in request.headers:
                headers[name] = request.headers[name]
        url = URL(_BASE + path, encoded=True)
        try:
            async with self._session().get(
                url, headers=headers, allow_redirects=False, timeout=_FILE_TIMEOUT
            ) as answer:
                if answer.status in (200, 206) and answer.content_type in _RECORDINGS:
                    return await self._give(request, answer)
                raw = await read_limited(answer.content, _LARGEST_CHOICE)
                status = answer.status
        except (aiohttp.ClientError, TimeoutError, OSError):
            if request.writer.output_size > 0:
                # Part of it is there already. Cutting the connection tells the browser.
                raise
            return _refused(503, "unavailable")
        if status < 400 or (raw and len(raw) > _LARGEST_CHOICE):
            return _refused(502, "unavailable")
        response = web.Response(status=status, body=raw or None)
        if raw:
            response.content_type = "application/json"
        return response

    @staticmethod
    async def _give(request: web.Request, answer: aiohttp.ClientResponse) -> web.StreamResponse:
        response = web.StreamResponse(status=answer.status)
        for name in _OF_A_FILE:
            if name in answer.headers:
                response.headers[name] = answer.headers[name]
        # The headers go out before the app would add its own.
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; sandbox",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            }
        )
        await response.prepare(request)
        async for piece in answer.content.iter_chunked(_A_PIECE):
            await response.write(piece)
        await response.write_eof()
        return response

    # --- the stream ---

    async def _ticket(self, request: web.Request) -> web.Response:
        if not self._socket:
            return _own(404, "radio_off")
        return web.json_response({"ticket": self._tickets.give(_person(request)[0])})

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        if not self._socket:
            return _refused(404, "not_found")
        if not self._tickets.take(request.query.get("ticket", ""), _person(request)[0]):
            return _refused(403, "foreign_request")
        outer = web.WebSocketResponse(
            heartbeat=20, max_msg_size=_LARGEST_FROM_A_PAGE, compress=False, timeout=5
        )
        if not outer.can_prepare(request):
            return _refused(400, "bad_record")
        if len(self._open) >= _MOST_STREAMS:
            return _refused(503, "too_many")
        self._open.add(outer)
        try:
            return await self._pass_on(request, outer)
        finally:
            self._open.discard(outer)

    async def _pass_on(
        self, request: web.Request, outer: web.WebSocketResponse
    ) -> web.StreamResponse:
        try:
            inner = await self._session().ws_connect(
                _BASE + "stream", headers=_headers(request), compress=0, autoping=True
            )
        except (aiohttp.ClientError, TimeoutError, OSError):
            return _refused(503, "unavailable")
        async with inner:
            await outer.prepare(request)
            await _join(outer, inner)
        return outer

    async def _helpers(self, _: web.Request) -> web.Response:
        return web.Response(
            text=_HELPERS, content_type="text/javascript", headers={"Cache-Control": "no-cache"}
        )

    async def shut(self, _: web.Application) -> None:
        """End the streams, or the app would wait for them."""
        for outer in list(self._open):
            with contextlib.suppress(ConnectionError, RuntimeError):
                await outer.close(code=aiohttp.WSCloseCode.GOING_AWAY)

    async def close(self, _: web.Application) -> None:
        if self._line is not None:
            await self._line.close()


class _TooLarge(Exception):
    pass


class _Body:
    """The body of a request, piece by piece as it comes, so that the app holds little of it.
    Not every request says how long it is."""

    def __init__(self, request: web.Request) -> None:
        self._request = request
        self.too_large = False

    async def pieces(self) -> AsyncIterator[bytes]:
        size = 0
        async for piece in self._request.content.iter_chunked(65536):
            size += len(piece)
            if size > _LARGEST_REQUEST:
                self.too_large = True
                raise _TooLarge
            yield piece


async def _join(outer: web.WebSocketResponse, inner: aiohttp.ClientWebSocketResponse) -> None:
    """Pass messages on in both directions until one end has had enough. Whoever is slow
    makes the other end wait, so nothing piles up here."""

    async def copy(
        source: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
        target: web.WebSocketResponse | aiohttp.ClientWebSocketResponse,
    ) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            while True:
                message = await source.receive()
                if message.type is aiohttp.WSMsgType.TEXT:
                    await target.send_str(message.data)
                elif message.type is aiohttp.WSMsgType.BINARY:
                    await target.send_bytes(message.data)
                else:
                    return

    ways = {asyncio.create_task(copy(outer, inner)), asyncio.create_task(copy(inner, outer))}
    try:
        await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for way in ways:
            way.cancel()
        await asyncio.gather(*ways, return_exceptions=True)
        await outer.close()
