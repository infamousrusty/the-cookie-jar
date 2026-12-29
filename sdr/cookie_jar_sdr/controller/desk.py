"""Where every call arrives: check it, do it, write it into the audit log."""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from typing import Any, Final, NamedTuple

import msgspec

from ..contracts import ContractError, IdKind, Outcome, as_data, from_mapping, ids
from ..interface.accounts import PlatformSettings
from ..interface.operations import HOUSE_OPERATIONS, OPERATIONS, Operation
from ..link import LOCAL_OPERATIONS, Allowed, Answer, Call, Caller, Problem, network_of
from ..link.calls import ENTER
from ..store import Database, StoreError, audit, settings
from ..store.times import now_us
from . import access

log = logging.getLogger(__name__)

#: The actor of somebody who is not signed in. What they typed as a name is not
#: written down: now and then it is a password.
NOBODY: Final = "nobody"
#: Refusals that say something about an attack. A forgotten field does not.
_NOTED: Final = frozenset({"sign_in_failed", "too_many_attempts", "not_allowed", "join_refused"})
#: A change of one of these can take a right from somebody.
_ABOUT_RIGHTS: Final = frozenset(
    {
        *("account", "users", "tokens", "house", "local"),
        *("settings", "notices", "band_plans", "catalogue"),
    }
)
#: All that a service can ask for. Which of it there is on this platform the handlers say.
_KNOWN: Final = {**OPERATIONS, **HOUSE_OPERATIONS, ENTER.name: ENTER}
_NOTE_AGAIN_S: Final = 60.0
#: Refusals of strangers that are written down within a minute. A flood would
#: otherwise fill the disk.
_NOTES_OF_STRANGERS: Final = 20
_NOTES_REMEMBERED: Final = 1_000

#: What kind of id each place in a path takes.
_PLACES: Final = {
    "user_id": re.compile(ids.pattern(IdKind.USER)),
    "token_id": re.compile(ids.pattern(IdKind.TOKEN)),
    "node_id": re.compile(ids.pattern(IdKind.NODE)),
    "device_id": re.compile(ids.pattern(IdKind.DEVICE)),
    "bookmark_id": re.compile(ids.pattern(IdKind.BOOKMARK)),
    "plan_id": re.compile(ids.pattern(IdKind.PLAN)),
    "profile_id": re.compile(ids.pattern(IdKind.PROFILE)),
    "job_id": re.compile(ids.pattern(IdKind.JOB)),
    "decoder_id": re.compile(ids.pattern(IdKind.DECODER)),
    "recording_id": re.compile(ids.pattern(IdKind.RECORDING)),
    "notice": re.compile(r"[a-z_]{1,32}\Z"),
}


class Request(NamedTuple):
    """A call whose form is right. Whether it is allowed is still open."""

    operation: Operation
    secret: str | None
    address: str
    places: dict[str, str]
    query: Any
    body: Any


class Reply(NamedTuple):
    """What a handler gives back."""

    result: msgspec.Struct | None = None
    secret: str | None = None
    ended: bool = False


class Work:
    """One transaction on behalf of one caller."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        request: Request,
        principal: access.Principal | None,
        platform: PlatformSettings,
        at_us: int,
    ) -> None:
        self.connection = connection
        self.request = request
        self.principal = principal
        self.settings = platform
        self.now_us = at_us
        #: What the audit log says was done, to what, and by whom.
        self.action = request.operation.name
        self.object_id = ""
        self.actor = _actor(request, principal)

    @property
    def person(self) -> access.Principal:
        """Who is asking, in an operation that needs somebody."""
        if self.principal is None:
            raise ContractError("not_signed_in")
        return self.principal

    def need_proof(self) -> None:
        """Refuse whoever has not given their password a moment ago. For what needs it only
        in some cases."""
        access.need_proof(self.person, now_us=self.now_us)


def _actor(request: Request, principal: access.Principal | None) -> str:
    if request.operation.name in LOCAL_OPERATIONS:
        return audit.LOCAL
    if principal is None:
        return NOBODY
    return principal.actor


Handler = Callable[["Desk", Request], Awaitable[Reply]]


class Desk:
    """The database, the handlers and the rules that hold for all of them."""

    def __init__(
        self,
        database: Database,
        handlers: dict[str, Handler],
        *,
        now: Callable[[], int] = now_us,
    ) -> None:
        self.database = database
        self.now = now
        self.clock = time.monotonic
        #: Called after everything that may have taken a right from somebody.
        self.rights_changed: Callable[[], None] = lambda: None
        self._handlers = handlers
        self._noted: OrderedDict[tuple[str, str, str, bytes], float] = OrderedDict()
        #: When the last refusals of strangers were written down.
        self._strangers: deque[float] = deque(maxlen=_NOTES_OF_STRANGERS)
        self._too_many_since = 0.0

    async def answer(self, call: Call, *, local: bool = False) -> Answer:
        """Do what was asked, or say why not. Never raises for what a client sent."""
        operation = (LOCAL_OPERATIONS if local else _KNOWN).get(call.operation)
        if operation is None or operation.name not in self._handlers:
            return _refusal(ContractError("not_found", "no such operation"))
        try:
            if call.only_asks:
                who = await self._allowed(operation, call.caller)
                return Answer(result=as_data(Allowed(user_id=who.user.user_id)))
            # A long file would keep everybody else waiting while it is checked.
            request = (
                await asyncio.to_thread(_read, operation, call)
                if operation.takes_much
                else _read(operation, call)
            )
            reply = await self._handlers[operation.name](self, request)
        except ContractError as exc:
            await self._note(operation, call, exc.code)
            return _refusal(exc)
        except StoreError:
            log.exception("the database failed at %s", operation.name)
            return _refusal(ContractError("unavailable"))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("%s failed", operation.name)
            return _refusal(ContractError("internal_error"))
        if operation.writes and operation.name.partition(".")[0] in _ABOUT_RIGHTS:
            self.rights_changed()
        return Answer(
            result=None if reply.result is None else as_data(reply.result),
            secret=reply.secret,
            ended=reply.ended,
        )

    async def let_in(self, operation: Operation, caller: Caller) -> access.Principal:
        """Somebody wants to stay for a while. Say who that is, or refuse."""
        call = Call(operation=operation.name, caller=caller)
        try:
            return await self._allowed(operation, caller)
        except ContractError as exc:
            await self._note(operation, call, exc.code)
            raise
        except StoreError:
            log.exception("the database failed at %s", operation.name)
            raise ContractError("unavailable") from None

    async def _allowed(self, operation: Operation, caller: Caller) -> access.Principal:
        """Who the caller is, if they may do this."""
        request = Request(operation, caller.secret, caller.address, {}, None, None)
        return await self.look(request, lambda on: on.person)

    async def write_down(
        self, operation: Operation, principal: access.Principal, address: str, object_id: str
    ) -> None:
        """Somebody who was let in begins with something. What cannot be written down does
        not happen."""

        def write(connection: sqlite3.Connection) -> None:
            audit.add(
                connection,
                at_us=self.now(),
                actor=principal.actor,
                action=operation.name,
                object_id=object_id,
                address=address,
            )

        try:
            await self.database.run(write)
        except StoreError:
            log.exception("the database failed at %s", operation.name)
            raise ContractError("unavailable") from None

    async def who_remains(
        self, operation: Operation, staying: list[tuple[str | None, bool]]
    ) -> list[access.Principal | ContractError]:
        """Who of those that were let in may still stay, and for the others why not. The
        second value of each says whether they have used their key since the last time."""

        def look(connection: sqlite3.Connection) -> list[access.Principal | ContractError]:
            at_us, hours = self.now(), settings.read(connection).idle_hours
            found = list[access.Principal | ContractError]()
            for secret, used in staying:
                principal = access.identify(connection, secret, now_us=at_us, idle_hours=hours)
                try:
                    if principal is None:
                        raise ContractError("not_signed_in")
                    access.admit(operation, principal, now_us=at_us)
                except ContractError as exc:
                    found.append(exc)
                    continue
                if used and principal.worth_a_touch(at_us):
                    access.touch(connection, principal, at_us)
                found.append(principal)
            return found

        return await self.database.run(look)

    async def look[T](self, request: Request, work: Callable[[Work], T]) -> T:
        """Read something, once it is clear that the caller may."""
        result, principal = await self.database.run(
            lambda connection: self._do(connection, request, work)
        )
        if principal is not None:
            await self._touch(principal)
        return result

    async def _touch(self, principal: access.Principal) -> None:
        """Store the time of the last use. Reading goes on if that is not possible."""
        at_us = self.now()
        if not principal.worth_a_touch(at_us):
            return
        try:
            await self.database.run(lambda connection: access.touch(connection, principal, at_us))
        except StoreError as exc:
            log.warning("the time of the last use could not be stored: %s", exc)

    async def act[T](self, request: Request, work: Callable[[Work], T]) -> T:
        """Change something. The change and its line in the log are one."""

        def noted(on: Work) -> T:
            result = work(on)
            audit.add(
                on.connection,
                at_us=on.now_us,
                actor=on.actor,
                action=on.action,
                object_id=on.object_id,
                address=request.address,
            )
            return result

        result, _ = await self.database.run(lambda connection: self._do(connection, request, noted))
        return result

    async def carry_out[T](
        self, request: Request, note: Callable[[Work], None], work: Callable[[], Awaitable[T]]
    ) -> T:
        """Do something that is not in the database. It is written down first, because
        what cannot be written down does not happen. If it fails, a second line says so."""

        def noted(on: Work) -> Work:
            note(on)
            return on

        on = await self.act(request, noted)
        try:
            return await work()
        except ContractError as exc:
            code = exc.code

            def failed(connection: sqlite3.Connection) -> None:
                audit.add(
                    connection,
                    at_us=self.now(),
                    actor=on.actor,
                    action=on.action,
                    object_id=on.object_id,
                    outcome=Outcome.FAILED,
                    code=code,
                    address=request.address,
                )

            try:
                await self.database.run(failed)
            except StoreError:
                log.exception("a failure could not be written down")
            raise

    def _do[T](
        self, connection: sqlite3.Connection, request: Request, work: Callable[[Work], T]
    ) -> tuple[T, access.Principal | None]:
        # Rights are read in the same transaction as the change, so a role that
        # was taken away a moment ago does not count any more.
        at_us = self.now()
        platform = settings.read(connection)
        principal = access.identify(
            connection, request.secret, now_us=at_us, idle_hours=platform.idle_hours
        )
        access.admit(request.operation, principal, now_us=at_us)
        return work(Work(connection, request, principal, platform, at_us)), principal

    async def _note(self, operation: Operation, call: Call, code: str) -> None:
        """Write a refusal down. The same one again only after a minute."""
        secret = call.caller.secret
        key = (
            operation.name,
            code,
            network_of(call.caller.address),
            b"" if secret is None else access.digest(secret),
        )
        moment = self.clock()
        last = self._noted.get(key)
        if code not in _NOTED or (last is not None and moment - last < _NOTE_AGAIN_S):
            return
        self._noted[key] = moment
        self._noted.move_to_end(key)
        if len(self._noted) > _NOTES_REMEMBERED:
            self._noted.popitem(last=False)

        def write(connection: sqlite3.Connection) -> None:
            at_us = self.now()
            hours = settings.read(connection).idle_hours
            principal = access.identify(
                connection, call.caller.secret, now_us=at_us, idle_hours=hours
            )
            if principal is None and not self._room_for_a_stranger(moment):
                return
            audit.add(
                connection,
                at_us=at_us,
                actor=NOBODY if principal is None else principal.actor,
                action=operation.name,
                outcome=Outcome.REFUSED,
                code=code,
                address=call.caller.address,
            )

        try:
            await self.database.run(write)
        except StoreError:
            log.exception("a refusal could not be written down")

    def _room_for_a_stranger(self, moment: float) -> bool:
        full = len(self._strangers) == _NOTES_OF_STRANGERS
        if full and moment - self._strangers[0] < _NOTE_AGAIN_S:
            if moment - self._too_many_since >= _NOTE_AGAIN_S:
                self._too_many_since = moment
                log.warning("more refusals of strangers than the audit log takes in a minute")
            return False
        self._strangers.append(moment)
        return True


def _refusal(exc: ContractError) -> Answer:
    return Answer(problem=Problem(code=exc.code, detail=exc.detail, wait_s=exc.wait_s))


def _read(operation: Operation, call: Call) -> Request:
    """Check the form of a call: the ids in the path, the query and the body."""
    if set(call.places) != set(operation.places):
        raise ContractError("bad_record", "wrong ids in the path")
    for name, value in call.places.items():
        if not _PLACES[name].match(value):
            raise ContractError("not_found")
    return Request(
        operation=operation,
        secret=call.caller.secret,
        address=call.caller.address,
        places=call.places,
        query=_part(operation.query, call.query, "query"),
        body=_part(operation.takes, call.body, "body"),
    )


def _part(kind: type[msgspec.Struct] | None, data: Any, name: str) -> Any:
    if kind is None:
        if data:
            raise ContractError("bad_record", f"no {name} expected")
        return None
    return from_mapping(kind, {} if data is None and name == "query" else data, strict=True)
