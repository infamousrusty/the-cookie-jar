"""The api as a process: one route for each operation of the table."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

import aiohttp
import msgspec
from aiohttp import HttpVersion11, web
from aiohttp.http_exceptions import HttpProcessingError

from ..contracts import ContractError, from_mapping
from ..interface.operations import (
    HOUSE_OPERATIONS,
    OPERATIONS,
    STREAM,
    Metrics,
    Operation,
    status_of,
)
from ..interface.stream import Ended
from ..link import (
    Allowed,
    Answer,
    Call,
    CallClient,
    Caller,
    Problem,
    Service,
    UnixListener,
    connects_as,
    expected_uid,
    network_of,
)
from ..link.between import pass_on
from ..link.calls import ADDRESS_HEADER, FILE_PATH, SECRET_HEADER, STREAM_PATH, result_of, whole
from ..link.media import MEDIA_PATH
from ..link.nodes import HEARTBEAT_S, KEY_HEADER, NODE_PATH, SERIAL_PATH, write
from ..link.ways import API as BASE
from ..link.ways import REFUSED_HEADER, Local, Unreachable
from ..link.wire import new_socket
from ..runtime import ConfigError, Paths, in_home_assistant, until_stopped
from .console import Console
from .door import House, person_of
from .guard import (
    COOKIE,
    Key,
    Pace,
    address_of,
    key_of,
    node_key_of,
    refuse_foreign,
    refuse_foreign_name,
)

log = logging.getLogger(__name__)

_LARGEST_FROM_A_PAGE: Final = 4096
#: Also ends a connection on which nothing is sent (aiohttp 3.14.4 or newer).
_IDLE_S: Final = 30.0
#: The time for a body to arrive as a whole.
_BODY_S: Final = 10.0
#: The same for a long one, over a slow line.
_LONG_BODY_S: Final = 45.0
#: Sign-ins that may wait at the controller. Each can take some seconds there, and
#: whoever is signed in already must not wait behind them.
_SIGN_INS: Final = 16
#: Values in a long body. Each takes some 70 bytes once it is read, however short it was
#: written. A file of 8 MB from a platform that is full has about 450,000.
_MOST_VALUES: Final = 600_000
_LONGEST_HEADER: Final = 16 * 1024
_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    # Without this aiohttp names itself and Python with their versions.
    "Server": "sdr",
    "X-Content-Type-Options": "nosniff",
}
#: What says which part of a file somebody wants, and what a file says about itself.
_OF_A_PART: Final = ("Range", "If-Range")
_OF_A_FILE: Final = (
    *("Content-Type", "Content-Length", "Content-Range", "Content-Disposition"),
    *("Accept-Ranges", "ETag", "Last-Modified"),
)
_A_PIECE: Final = 64 * 1024
_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class Api:
    """The routes, and what holds for all of them."""

    def __init__(
        self,
        client: CallClient,
        controller: Local,
        *,
        front_uid: int | None,
        in_house: bool = False,
        for_machines: bool = False,
        pace: Pace | None = None,
        console: Console | None = None,
    ) -> None:
        self._client = client
        self._controller = controller
        #: The user that ``web`` runs as, or the app of Home Assistant. ``None`` when
        #: listening on a port of this machine with nobody in front.
        self._front_uid = front_uid
        #: Whether other machines call here, and nobody else.
        self._for_machines = for_machines
        #: The people whom that app has let in. Without it they sign in here.
        self._house = House(client) if in_house else None
        self._pace = pace or Pace()
        self._sign_ins = 0
        #: One long body is checked and passed on at a time, because each takes much memory.
        self._file = asyncio.Lock()
        #: The people who are sending one.
        self._sending = set[str]()
        self._stopping = asyncio.Event()
        self.app = web.Application(middlewares=[self._around])
        self.app.on_shutdown.append(self._stop)
        if not in_house:
            for path in (NODE_PATH, MEDIA_PATH, SERIAL_PATH):
                self.app.router.add_get(BASE + path, self._node)
        if not for_machines:
            self.app.router.add_get(BASE + STREAM.path, self._stream)
        offered = HOUSE_OPERATIONS if in_house else OPERATIONS
        for operation in offered.values():
            if for_machines and not operation.by_machine:
                continue
            self.app.router.add_route(
                operation.method,
                BASE + operation.path,
                self._route(operation) if operation.file is None else self._file_route(operation),
                expect_handler=_expected,
            )
        #: What needs no counting, because it is only read out of the memory.
        self._pages = frozenset[str]()
        if console is not None:
            self._pages = frozenset(console.paths)
            for path in console.paths:
                self.app.router.add_get(path, console.answer)

    def runner(self) -> web.AppRunner:
        """What listens for this api, with the limits of its connections."""
        return web.AppRunner(
            self.app,
            # It would record the address and the path of everybody.
            access_log=None,
            keepalive_timeout=_IDLE_S,
            lingering_time=2.0,
            max_line_size=4096,
            # A browser sends the cookies of every service on 127.0.0.1 along.
            max_field_size=_LONGEST_HEADER,
            logger=http_log(),
            auto_decompress=False,
            shutdown_timeout=10,
        )

    async def _stop(self, _: web.Application) -> None:
        """End the connections that would last for ever, or the service waits for them."""
        self._stopping.set()

    @web.middleware
    async def _around(self, request: web.Request, handler: _Handler) -> web.StreamResponse:
        """Every answer has the same form and the same headers, errors included."""
        try:
            if self._front_uid is not None and connects_as(request) != self._front_uid:
                log.warning("refused user %s", connects_as(request))
                raise web.HTTPForbidden
            if self._house is not None:
                self._pace.take(person_of(request).person_id)
            elif request.path not in self._pages:
                self._pace.take(network_of(self._address_of(request)))
            if self._front_uid is None and not self._for_machines:
                refuse_foreign_name(request)
            response = await handler(request)
        except ContractError as exc:
            response = _refused(Problem(code=exc.code, detail=exc.detail, wait_s=exc.wait_s))
        except web.HTTPRequestEntityTooLarge:
            response = _refused(Problem(code="too_large"))
        except web.HTTPNotFound:
            response = _refused(Problem(code="not_found"))
        except web.HTTPMethodNotAllowed as exc:
            response = _refused(Problem(code="not_found", detail="no such method"), status=405)
            response.headers["Allow"] = exc.headers["Allow"]
        except web.HTTPForbidden:
            response = _refused(Problem(code="not_allowed"))
        except (web.HTTPException, web.RequestPayloadError):
            response = _refused(Problem(code="bad_record", detail="not a whole request"))
        except Exception:
            log.exception("%s failed", request.method)
            response = _refused(Problem(code="internal_error"))
        for name, value in _HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @property
    def _behind_web(self) -> bool:
        return self._front_uid is not None

    def _address_of(self, request: web.Request) -> str:
        return address_of(request, behind_web=self._behind_web)

    async def _node(self, request: web.Request) -> web.StreamResponse:
        """The connection of a remote machine, passed on to the controller.

        The machine is not answered before the controller knows its key, so nobody
        else gets a connection that lasts.
        """
        key = node_key_of(request)
        inner = await self._connect(request, request.path.removeprefix(BASE), {KEY_HEADER: key})
        return await pass_on(request, inner, new_socket(HEARTBEAT_S), self._stopping)

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        """The connection of a page. A page of another site can open one as well, with
        the cookie of whoever sits there, and could read everything that comes."""
        if self._house is not None:
            inner = await self._connect_in_house(self._house, request)
        else:
            key = key_of(request)
            if key.from_cookie:
                refuse_foreign(request, behind_web=self._behind_web)
            headers = {ADDRESS_HEADER: self._address_of(request)}
            if key.secret is not None:
                headers[SECRET_HEADER] = key.secret
            inner = await self._connect(request, STREAM_PATH, headers)
        outer = new_socket(HEARTBEAT_S, _LARGEST_FROM_A_PAGE)
        last_words = write(Ended(code="unavailable"))
        return await pass_on(request, inner, outer, self._stopping, last_words)

    async def _connect_in_house(
        self, house: House, request: web.Request
    ) -> aiohttp.ClientWebSocketResponse:
        """The app has seen to it that this comes from its own page."""
        person = person_of(request)
        secret = await house.secret_of(person)
        try:
            return await self._connect(request, STREAM_PATH, {SECRET_HEADER: secret})
        except ContractError as exc:
            if exc.code != "not_signed_in":
                raise
        house.forget(person, secret)
        secret = await house.secret_of(person)
        return await self._connect(request, STREAM_PATH, {SECRET_HEADER: secret})

    async def _connect(
        self, request: web.Request, path: str, headers: dict[str, str]
    ) -> aiohttp.ClientWebSocketResponse:
        """Ask the controller to let a client in."""
        if request.headers.get("Upgrade", "").lower() != "websocket":
            raise ContractError("bad_record", "this is for a WebSocket")
        try:
            return await self._controller.connect(headers, path=path)
        except Unreachable:
            raise ContractError("unavailable") from None

    def _route(self, operation: Operation) -> _Handler:
        async def handle(request: web.Request) -> web.StreamResponse:
            # In the app of Home Assistant that has done both, and there is no key.
            key = Key(None, from_cookie=False) if self._house else key_of(request)
            if operation.writes and key.from_cookie and not operation.by_machine:
                refuse_foreign(request, behind_web=self._behind_web)
            call = Call(
                operation=operation.name,
                caller=Caller(secret=key.secret, address=self._address_of(request)),
                places={name: request.match_info[name][:40] for name in operation.places},
                query=_query(operation, request),
            )
            if operation.takes_much:
                answer = await self._ask_much(operation, call, request)
            else:
                body = _checked(operation, request, await _received(operation, request))
                answer = await self._ask(request, msgspec.structs.replace(call, body=body))
            if answer.problem is not None:
                response = _refused(answer.problem)
                if answer.problem.code == "not_signed_in" and key.from_cookie and key.secret:
                    _forget(response)
                return response
            if operation.plain is not None:
                return web.Response(
                    body=result_of(answer, Metrics).text.encode(),
                    headers={"Content-Type": operation.plain},
                )
            empty = answer.result is None
            response = web.Response(status=204) if empty else _json(answer.result)
            if answer.secret is not None:
                response.set_cookie(
                    COOKIE, answer.secret, path="/", secure=True, httponly=True, samesite="Strict"
                )
            elif answer.ended:
                _forget(response)
            return response

        return handle

    def _file_route(self, operation: Operation) -> _Handler:
        """What gives a file and no record. It is passed on as it comes, so however large it
        is, no more than a piece of it is ever here."""

        async def handle(request: web.Request) -> web.StreamResponse:
            if request.query:
                raise ContractError("bad_record", "no query expected")
            path = f"{FILE_PATH}/{next(iter(request.match_info.values()))}"
            headers = {
                name: request.headers[name] for name in _OF_A_PART if name in request.headers
            }
            if self._house is not None:
                return await self._fetch_in_house(self._house, request, path, headers)
            key = key_of(request)
            headers[ADDRESS_HEADER] = self._address_of(request)
            if key.secret is not None:
                headers[SECRET_HEADER] = key.secret
            return await self._fetch(request, path, headers)

        return handle

    async def _fetch_in_house(
        self, house: House, request: web.Request, path: str, headers: dict[str, str]
    ) -> web.StreamResponse:
        person = person_of(request)
        secret = await house.secret_of(person)
        try:
            return await self._fetch(request, path, {**headers, SECRET_HEADER: secret})
        except ContractError as exc:
            if exc.code != "not_signed_in":
                raise
        house.forget(person, secret)
        secret = await house.secret_of(person)
        return await self._fetch(request, path, {**headers, SECRET_HEADER: secret})

    async def _fetch(
        self, request: web.Request, path: str, headers: dict[str, str]
    ) -> web.StreamResponse:
        try:
            async with self._controller.fetch(headers, path=path) as inner:
                response = web.StreamResponse(status=inner.status)
                for name in _OF_A_FILE:
                    if name in inner.headers:
                        response.headers[name] = inner.headers[name]
                response.headers.update(_HEADERS)
                await response.prepare(request)
                try:
                    async for piece in inner.content.iter_chunked(_A_PIECE):
                        await response.write(piece)
                    await response.write_eof()
                except (aiohttp.ClientError, OSError) as exc:
                    # Half of the file is out already. A refusal would become a part of it,
                    # so the connection ends, and whoever reads knows that something is
                    # missing. Often it is the reader who has gone.
                    log.info("a file was not sent to its end: %s", type(exc).__name__)
                    if request.transport is not None:
                        request.transport.abort()
                return response
        except Unreachable:
            raise ContractError("unavailable") from None

    async def _ask_much(self, operation: Operation, call: Call, request: web.Request) -> Answer:
        """Ask for something with a long body. Nobody reads that for a stranger, or for
        somebody who may not do this, and each person sends one at a time."""
        asked = Call(operation=call.operation, caller=call.caller, only_asks=True)
        answer = await self._ask(request, asked)
        if answer.problem is not None:
            return answer
        user_id = result_of(answer, Allowed).user_id
        if user_id in self._sending:
            raise ContractError("too_many_requests", "one file at a time", wait_s=5)
        self._sending.add(user_id)
        try:
            raw = await _received(operation, request)
            # Whoever sends slowly waits here for nobody, and nobody for them.
            async with self._file:
                # The service goes on with other work while a long file is checked.
                body = await asyncio.to_thread(_checked, operation, request, raw)
                return await self._ask(request, msgspec.structs.replace(call, body=body))
        finally:
            self._sending.discard(user_id)

    async def _ask(self, request: web.Request, call: Call) -> Answer:
        if self._house is not None:
            return await self._house.ask(person_of(request), call)
        if call.operation != "account.sign_in":
            return await self._client.call(call)
        if self._sign_ins >= _SIGN_INS:
            raise ContractError("too_many_requests", "too many sign-ins at once", wait_s=5)
        self._sign_ins += 1
        try:
            return await self._client.call(call)
        finally:
            self._sign_ins -= 1


async def _expected(request: web.Request) -> None:
    """``Expect: 100-continue`` is answered. Anything else would come before our own
    checks and headers, so it is left out here, as RFC 9110 allows."""
    continues = request.headers["Expect"].lower() == "100-continue"
    if continues and request.version == HttpVersion11:
        await request.writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        request.writer.output_size = 0


def _without_contents(record: logging.LogRecord) -> bool:
    """A request that is no HTTP says nothing about the service, and what the library
    logs of it can hold a cookie or a token."""
    if record.exc_info and isinstance(record.exc_info[1], HttpProcessingError):
        record.exc_info, record.exc_text = None, None
        record.levelno, record.levelname = logging.DEBUG, "DEBUG"
        return log.isEnabledFor(logging.DEBUG)
    return True


def http_log() -> logging.Logger:
    """The log for the HTTP library."""
    found = logging.getLogger(f"{__name__}.http")
    found.addFilter(_without_contents)
    return found


def _forget(response: web.Response) -> None:
    response.del_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Strict")


def _json(data: Any, *, status: int = 200) -> web.Response:
    return web.Response(
        body=msgspec.json.encode(data), status=status, content_type="application/json"
    )


def _refused(problem: Problem, *, status: int | None = None) -> web.Response:
    body = {"code": problem.code, "detail": problem.detail}
    response = _json({"error": body}, status=status or status_of(problem.code))
    response.headers[REFUSED_HEADER] = problem.code
    if problem.wait_s is not None:
        response.headers["Retry-After"] = str(problem.wait_s)
    return response


async def _received(operation: Operation, request: web.Request) -> bytes:
    """The whole body."""
    try:
        async with asyncio.timeout(_LONG_BODY_S if operation.takes_much else _BODY_S):
            return await whole(request.content, operation.largest)
    except TimeoutError:
        raise ContractError("bad_record", "the body did not arrive in time") from None


def _checked(operation: Operation, request: web.Request, raw: bytes) -> Any:
    """The body as decoded JSON, if this operation takes one and it is right."""
    if operation.takes is None:
        if raw:
            raise ContractError("bad_record", "no body expected")
        return None
    if request.content_type != "application/json":
        raise ContractError("bad_record", "the body is not application/json")
    if operation.takes_much and sum(map(raw.count, (b",", b"[", b"{"))) > _MOST_VALUES:
        raise ContractError("too_large", "too many values")
    try:
        data = msgspec.json.decode(raw)
    except (msgspec.DecodeError, UnicodeDecodeError, RecursionError):
        raise ContractError("bad_record", "not JSON") from None
    from_mapping(operation.takes, data, strict=True)
    return data


def _query(operation: Operation, request: web.Request) -> dict[str, Any] | None:
    """The query with its numbers read as numbers, or a refusal."""
    given = dict(request.query)
    if len(given) != len(request.query):
        raise ContractError("bad_record", "a query field is given twice")
    if operation.query is None:
        if given:
            raise ContractError("bad_record", "no query expected")
        return None
    if set(given) - set(operation.query.__struct_fields__):
        raise ContractError("bad_record", "unknown query field")
    try:
        # Text from an address is no JSON, so "50" may stand for 50 here.
        record = msgspec.convert(given, operation.query, strict=False)
    except msgspec.ValidationError:
        raise ContractError("bad_record", "a query field is wrong") from None
    return {name: value for name, value in msgspec.to_builtins(record).items() if value is not None}


def _port(environment: Mapping[str, str]) -> tuple[str, int] | None:
    """The address to listen on without ``web``: of this machine only."""
    text = environment.get("SDR_API_LISTEN", "")
    if not text:
        return None
    host, _, port = text.rpartition(":")
    try:
        address, number = ipaddress.ip_address(host.strip("[]")), int(port)
    except ValueError:
        raise ConfigError("SDR_API_LISTEN is not an address and a port") from None
    if not address.is_loopback or not 0 <= number <= 65535:
        raise ConfigError("SDR_API_LISTEN must be an address of this machine, like 127.0.0.1:8460")
    return str(address), number


def other_sockets(environment: Mapping[str, str]) -> tuple[int, ...]:
    """It has a port of its own only where nobody is in front."""
    return (socket.AF_INET, socket.AF_INET6) if environment.get("SDR_API_LISTEN") else ()


async def serve(environment: Mapping[str, str]) -> None:
    """Run until the process is told to stop."""
    paths, port = Paths.read(environment), _port(environment)
    in_house = in_home_assistant(environment)
    if in_house and port is not None:
        # Whoever can reach that port could say that they are anybody.
        raise ConfigError("SDR_API_LISTEN and SDR_SIGN_IN=home-assistant exclude each other")
    front = Service.APP if in_house else Service.WEB
    front_uid = expected_uid(front, listener=Service.API) if port is None else None
    path = paths.controller_socket
    async with CallClient(path) as client, Local(path) as controller:
        api = Api(
            client,
            controller,
            front_uid=front_uid,
            in_house=in_house,
            console=Console.configured(environment),
        )
        runner = api.runner()
        await runner.setup()
        site: web.BaseSite
        if port is None:
            site = web.SockSite(runner, UnixListener(paths.api_socket).open())
        else:
            site = web.TCPSite(runner, *port)
        try:
            await site.start()
            log.info("ready")
            await until_stopped()
        finally:
            await runner.cleanup()
