"""The two ways to the other end of a connection: a Unix socket, and HTTPS."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, Final

import aiohttp
import msgspec

from ..contracts import ContractError, as_data, from_mapping
from ..contracts.errors import ERROR_CODES
from ..interface import OPERATIONS, Joined, JoinRequest
from .calls import whole
from .nodes import HEARTBEAT_S, LARGEST_MESSAGE, NODE_PATH

log = logging.getLogger(__name__)

#: Where the api listens below the address of the platform.
API: Final = "/api/v1"
#: The code of a refusal. Whoever asks for a WebSocket and does not get it can read the
#: headers of the answer, and not its body.
REFUSED_HEADER: Final = "X-Sdr-Refused"
#: What OpenSSL says of a certificate that is not valid yet, and of one that has expired.
_OTHER_TIME: Final = (9, 10)
_PATIENCE: Final = aiohttp.ClientTimeout(total=20, connect=10)
#: Nobody has to read fast, but whoever sends has to go on.
_FOR_A_FILE: Final = aiohttp.ClientTimeout(total=None, sock_connect=2, sock_read=30)
#: All of it, a part of it, or none because there is no such part.
_A_FILE: Final = (200, 206, 416)
_LARGEST_ANSWER: Final = 64 * 1024
_BACKOFF_S: Final = (0.25, 0.5, 1.0, 2.0, 5.0)
#: A connection that ends sooner than this has failed, too.
_STEADY_S: Final = 5.0

Connecting = Awaitable[aiohttp.ClientWebSocketResponse]
Connect = Callable[[], Connecting]


class Unreachable(Exception):
    """Nobody is there, or whoever answers is not the one that was meant."""


class WrongServer(Unreachable):
    """Somebody is there, and has not the certificate that was meant. To try again is no use."""


async def keep_connected(
    name: str, connect: Connect, work: Callable[[aiohttp.ClientWebSocketResponse], Awaitable[None]]
) -> None:
    """Connect, work until the connection ends, and begin again."""
    failures, said = 0, ""
    clock = asyncio.get_running_loop().time
    while True:
        try:
            socket = await connect()
        except (Unreachable, ContractError) as exc:
            if str(exc) != said:
                # Once for each reason, or the log would hold nothing else.
                said = str(exc)
                log.warning("no connection to %s: %s", name, said)
        else:
            log.info("connected to %s", name)
            since, said = clock(), ""
            await work(socket)
            if clock() - since >= _STEADY_S:
                failures = 0
            log.info("the connection to %s has ended", name)
        await asyncio.sleep(_BACKOFF_S[min(failures, len(_BACKOFF_S) - 1)])
        failures += 1


async def _open(
    session: aiohttp.ClientSession, url: str, headers: dict[str, str]
) -> aiohttp.ClientWebSocketResponse:
    """A WebSocket, or :class:`Unreachable`, or the refusal of a key."""
    try:
        return await session.ws_connect(
            url,
            headers=headers,
            heartbeat=HEARTBEAT_S,
            max_msg_size=LARGEST_MESSAGE,
            compress=0,
        )
    except aiohttp.WSServerHandshakeError as exc:
        # Whatever stands in between may refuse as well, and then does not say it like this.
        code = "" if exc.headers is None else exc.headers.get(REFUSED_HEADER, "")
        if code not in ERROR_CODES:
            raise Unreachable(f"it answers with status {exc.status}") from None
        raise ContractError(code) from None
    except (TimeoutError, aiohttp.ClientError, OSError) as exc:
        raise _nobody(exc) from None


class Local:
    """A service of the same machine, behind a Unix socket."""

    def __init__(self, path: Path) -> None:
        self._session = aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(path=str(path), limit=0),
            timeout=_PATIENCE,
            cookie_jar=aiohttp.DummyCookieJar(),
            trust_env=False,
        )

    async def __aenter__(self) -> Local:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._session.close()

    async def connect(
        self, headers: dict[str, str] | None = None, *, path: str = NODE_PATH
    ) -> aiohttp.ClientWebSocketResponse:
        """A connection, by default the one for the messages of a node."""
        return await _open(self._session, f"http://local{path}", headers or {})

    @contextlib.asynccontextmanager
    async def fetch(
        self, headers: dict[str, str], *, path: str
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """A file or a part of it, or the refusal. It can take as long as its reader likes."""
        try:
            response = await self._session.get(
                f"http://local{path}", headers=headers, timeout=_FOR_A_FILE, allow_redirects=False
            )
        except (TimeoutError, aiohttp.ClientError, OSError) as exc:
            raise _nobody(exc) from None
        async with response:
            code = response.headers.get(REFUSED_HEADER, "")
            if code in ERROR_CODES:
                raise ContractError(code)
            if response.status not in _A_FILE:
                raise Unreachable(f"it answers with status {response.status}")
            yield response


class Remote:
    """The platform at an address, checked with its certificate."""

    def __init__(self, url: str, authority: str, *, pinned: bool = False) -> None:
        self._url = url
        if pinned and not authority:
            # Any server at all would do then.
            raise ContractError("bad_record", "the certificate of the server is missing")
        # With an authority given, no other one counts: not even a public one.
        try:
            trust = ssl.create_default_context(cadata=authority or None)
        except ssl.SSLError:
            raise ContractError("bad_record", "the certificate of the authority") from None
        trust.minimum_version = ssl.TLSVersion.TLSv1_2
        # The one certificate that counts is the server's own, whatever name is in it.
        trust.check_hostname = not pinned
        self._session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=trust),
            timeout=_PATIENCE,
            cookie_jar=aiohttp.DummyCookieJar(),
            trust_env=False,
        )

    async def __aenter__(self) -> Remote:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._session.close()

    async def join(self, request: JoinRequest) -> Joined:
        """Give the code and get a key. The code is sent only after the server has
        shown a certificate of the right authority."""
        try:
            async with self._session.post(
                self._url + API + OPERATIONS["nodes.join"].path,
                json=as_data(request),
                allow_redirects=False,
            ) as response:
                raw = await whole(response.content, _LARGEST_ANSWER)
                status = response.status
        except (TimeoutError, aiohttp.ClientError, OSError) as exc:
            raise _nobody(exc) from None
        try:
            data: Any = msgspec.json.decode(raw)
        except (msgspec.DecodeError, UnicodeDecodeError, RecursionError):
            raise Unreachable(f"it answers with status {status} and is not the platform") from None
        if status != 200:
            raise ContractError(_code(data))
        return from_mapping(Joined, data)

    async def connect(self, key: str, *, path: str = NODE_PATH) -> aiohttp.ClientWebSocketResponse:
        """A connection of this node, by default the one for its messages."""
        return await _open(
            self._session, self._url + API + path, {"Authorization": f"Bearer {key}"}
        )


def _nobody(exc: BaseException) -> Unreachable:
    """The reason in words, without the address that the message would repeat."""
    if isinstance(exc, aiohttp.ClientConnectorCertificateError):
        if getattr(exc.certificate_error, "verify_code", 0) in _OTHER_TIME:
            return Unreachable(
                "by the clock of this machine its certificate is not valid now:"
                " look whether both clocks are right"
            )
        return WrongServer("its certificate is not one of the expected authority")
    if isinstance(exc, aiohttp.ClientConnectorSSLError):
        return Unreachable("it does not speak HTTPS as expected")
    if isinstance(exc, TimeoutError):
        return Unreachable("it does not answer")
    return Unreachable("there is no connection")


def _code(data: Any) -> str:
    """The code of a refusal, if it is one that we know."""
    error = data.get("error") if isinstance(data, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and code in ERROR_CODES else "unavailable"
