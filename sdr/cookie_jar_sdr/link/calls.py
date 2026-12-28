"""One call from a service to the controller, and its answer."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Annotated, Any, Final

import aiohttp
import msgspec
from msgspec import Meta

from ..contracts import ContractError, Part, decode, encode
from ..contracts.base import PLAIN, Code, Private
from ..contracts.base import whole as pattern_of
from ..interface import accounts as a
from ..interface.operations import Operation

CALL_PATH: Final = "/call"
#: Where a page is connected to the controller, and the headers by which ``api`` tells
#: whose page it is.
STREAM_PATH: Final = "/stream"
#: Where the file of a recording is, with its id behind this. It takes the same headers.
FILE_PATH: Final = "/file"
SECRET_HEADER: Final = "X-Sdr-Secret"  # nosec B105 - the name of a header
ADDRESS_HEADER: Final = "X-Sdr-Address"
#: The controller answers a sign-in in about a second on a slow machine.
_PATIENCE: Final = aiohttp.ClientTimeout(total=30, sock_connect=2)
_LARGEST_ANSWER: Final = 8 * 1024 * 1024


class Caller(Private, frozen=True, kw_only=True):
    """On whose behalf a service calls."""

    #: The secret of a sign-in or a token, as the client sent it.
    secret: Annotated[str, Meta(max_length=200)] | None = None
    #: The client's address as the entry service saw it. For the audit log and
    #: the limit of attempts; no right depends on it.
    address: Annotated[str, Meta(max_length=45, pattern=PLAIN)] = ""


class Call(Private, frozen=True, kw_only=True):
    """What a client wants. The controller checks everything in it again."""

    operation: Annotated[str, Meta(max_length=60)]
    caller: Caller = Caller()
    #: The ids in the path.
    places: dict[str, Annotated[str, Meta(max_length=40)]] = msgspec.field(default_factory=dict)
    query: dict[str, Any] | None = None
    body: Any = None
    #: Do nothing yet, and only say whether the caller may do it. The answer is an
    #: :class:`Allowed`.
    only_asks: bool = False


class Allowed(Part, frozen=True, kw_only=True):
    """The caller may do what was asked about."""

    #: Who that is.
    user_id: a.UserId


class Problem(Part, frozen=True, kw_only=True):
    """Why something was refused."""

    code: Code
    #: Names a field, and never its value.
    detail: str = ""
    wait_s: int | None = None


class Answer(Private, frozen=True, kw_only=True):
    """What the controller says: a result or a problem."""

    result: Any = None
    problem: Problem | None = None
    #: The secret of a new sign-in. The entry service puts it into a cookie, and
    #: never into the body.
    secret: str | None = None
    #: The sign-in that was used is over, so the browser can forget it.
    ended: bool = False


class NewAdministrator(Private, frozen=True, kw_only=True):
    """An administrator, made or given a new password on the machine itself."""

    name: a.AccountName
    password: a.Password


class Status(Part, frozen=True, kw_only=True):
    """What ``sdrctl status`` shows."""

    version: str
    schema_version: int
    accounts: int
    administrators: int


class BackupWish(Private, frozen=True, kw_only=True):
    """A backup that something asks for again and again."""

    #: How many of the backups that were asked for stay, the new one among them. 0: all.
    keep: Annotated[int, Meta(ge=0, le=100)] = 0


class BackupFile(Part, frozen=True, kw_only=True):
    """Where a backup lies."""

    path: str


class Person(Private, frozen=True, kw_only=True):
    """Somebody who has signed in to Home Assistant."""

    #: The id that they have there.
    person_id: Annotated[str, Meta(pattern=pattern_of(r"[A-Za-z0-9_-]{1,64}"))]
    #: The name that they have there, for people to read.
    name: Annotated[str, Meta(max_length=200, pattern=PLAIN)] = ""


#: By this ``api`` gets a sign-in for somebody whom the app has let in. No request from
#: outside leads to it.
ENTER: Final = Operation(
    "house.enter", "POST", "", "Come in from Home Assistant", None, takes=Person, gives=a.Me
)
#: What only ``sdrctl`` on the machine can ask, over a socket of its own.
LOCAL_OPERATIONS: Final[dict[str, Operation]] = {
    operation.name: operation
    for operation in (
        Operation("local.status", "GET", "", "How the controller is", None, gives=Status),
        Operation(
            "local.administrator",
            "POST",
            "",
            "Add an administrator, or give one a new password",
            None,
            takes=NewAdministrator,
            gives=a.User,
        ),
        Operation(
            "local.backup",
            "POST",
            "",
            "Back the database up",
            None,
            takes=BackupWish,
            gives=BackupFile,
        ),
    )
}


async def whole(content: aiohttp.StreamReader, limit: int) -> bytes:
    """All of an answer. ``read`` by itself gives only what has arrived so far."""
    data = bytearray()
    while part := await content.read(limit + 1 - len(data)):
        data += part
        if len(data) > limit:
            raise ContractError("too_large")
    return bytes(data)


class CallClient:
    """A service's connection to the controller."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> CallClient:
        self._session = aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(path=str(self._path), limit=64),
            timeout=_PATIENCE,
            # A service has no use for cookies or for the environment's proxies.
            cookie_jar=aiohttp.DummyCookieJar(),
            trust_env=False,
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def call(self, call: Call) -> Answer:
        """Ask the controller. A controller that does not answer is a problem too."""
        if self._session is None:
            raise RuntimeError("the client is not open")
        try:
            async with self._session.post(
                f"http://controller{CALL_PATH}",
                # As a file, so that a long one is written piece by piece.
                data=io.BytesIO(encode(call)),
                headers={"Content-Type": "application/json"},
            ) as response:
                if response.status != 200:
                    return _problem("unavailable")
                return decode(Answer, await whole(response.content, _LARGEST_ANSWER))
        except (TimeoutError, aiohttp.ClientError, OSError):
            return _problem("unavailable")
        except ContractError as exc:
            return _problem(exc.code)


def _problem(code: str) -> Answer:
    return Answer(problem=Problem(code=code))


def result_of(answer: Answer, kind: type[msgspec.Struct]) -> Any:
    """The result as a record, or the problem raised as an error."""
    problem = answer.problem
    if problem is not None:
        raise ContractError(problem.code, problem.detail, wait_s=problem.wait_s)
    return msgspec.convert(answer.result, kind)
