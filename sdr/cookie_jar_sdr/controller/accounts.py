"""Sign in, sign out, accounts, tokens."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Final

from ..contracts import ContractError, IdKind, new_id
from ..interface import AccountChange, Me, NewToken, Role, TokenList, User, UserList
from ..store import accounts as store
from ..store.times import DAY, as_time
from . import access
from .attempts import Attempts
from .desk import Desk, Handler, Reply, Request, Work
from .passwords import Passwords, refuse_weak

MOST_USERS: Final = 100
MOST_TOKENS: Final = 100
MOST_SIGN_INS: Final = 20


def me(principal: access.Principal) -> Me:
    ends = principal.proof_ends_us
    return Me(
        user=principal.user,
        role=principal.role,
        token_id=principal.token_id,
        expires_at=as_time(principal.expires_us),
        verified_until=None if ends is None else as_time(ends),
    )


async def who_i_am(desk: Desk, request: Request) -> Reply:
    """The account behind the key of this request."""
    return Reply(me(await desk.look(request, lambda on: on.person)))


def _account(on: Work, user_id: str) -> store.Account:
    found = store.by_id(on.connection, user_id)
    if found is None:
        raise ContractError("not_found")
    return found


def _keep_an_administrator(connection: sqlite3.Connection) -> None:
    """Called after a change and before it counts."""
    if store.count(connection)[1] == 0:
        raise ContractError("last_administrator")


class Accounts:
    """The handlers that need passwords, tokens or accounts."""

    def __init__(self, passwords: Passwords, attempts: Attempts) -> None:
        self._passwords = passwords
        self._attempts = attempts

    def handlers(self) -> dict[str, Handler]:
        return {
            "account.sign_in": self.sign_in,
            "account.sign_out": self.sign_out,
            "account.read": who_i_am,
            "account.prove": self.prove,
            "account.password": self.change_password,
            "users.list": self.users,
            "users.create": self.create_user,
            "users.change": self.change_user,
            "users.remove": self.remove_user,
            "tokens.list": self.tokens,
            "tokens.create": self.create_token,
            "tokens.remove": self.remove_token,
            "local.administrator": self.administrator,
        }

    async def _check(
        self,
        request: Request,
        account: str,
        password: str,
        stored: str | None,
        *,
        stranger: bool = False,
    ) -> None:
        """Compare a password, with the limits that hold for every such try.

        ``account`` is what failures are counted for: the name for strangers and the
        id for whoever is signed in, so that the one does not slow down the other.
        """
        delay = self._attempts.begin(request.address, account)
        if delay:
            await asyncio.sleep(delay)
        try:
            same = await self._passwords.matches(password, stored, stranger=stranger)
        except ContractError:
            self._attempts.not_made(request.address, account)
            raise
        if not same:
            raise ContractError("sign_in_failed")
        self._attempts.succeeded(request.address, account)

    async def _hash_new(self, password: str, name: str) -> str:
        refuse_weak(password, name)
        return await self._passwords.hash(password)

    # --- one's own sign-in ---

    async def sign_in(self, desk: Desk, request: Request) -> Reply:
        name = request.body.name.strip().lower()
        known = await desk.look(request, lambda on: store.by_name(on.connection, name))
        usable = known is not None and not known.user.disabled
        await self._check(
            request,
            name,
            request.body.password,
            known.password if known and usable else None,
            stranger=True,
        )
        if known is None:  # cannot be: nobody's password never matches
            raise ContractError("sign_in_failed")
        renewed = (
            await self._passwords.hash(request.body.password)
            if Passwords.outdated(known.password)
            else None
        )
        secret = access.new_secret(access.SIGN_IN_PREFIX)

        def enter(on: Work) -> access.Principal:
            now = store.by_id(on.connection, known.user.user_id)
            if now is None or now.user.disabled or now.password != known.password:
                raise ContractError("sign_in_failed")
            if renewed is not None:
                store.set_password(on.connection, known.user.user_id, renewed)
            if on.principal is not None and on.principal.sign_in_id is not None:
                # The browser forgets the old sign-in, so the server does too.
                store.end_sign_in(on.connection, on.principal.sign_in_id)
            store.add_sign_in(
                on.connection,
                new_id(IdKind.SIGN_IN),
                known.user.user_id,
                access.digest(secret),
                now_us=on.now_us,
                expires_us=on.now_us + access.LONGEST_SIGN_IN_US,
                most=MOST_SIGN_INS,
            )
            on.actor = known.user.user_id
            return identified(on, secret)

        return Reply(me(await desk.act(request, enter)), secret=secret)

    async def sign_out(self, desk: Desk, request: Request) -> Reply:
        def leave(on: Work) -> None:
            store.end_sign_in(on.connection, on.person.sign_in_id or "")

        await desk.act(request, leave)
        return Reply(ended=True)

    async def prove(self, desk: Desk, request: Request) -> Reply:
        mine = await desk.look(request, lambda on: _account(on, on.person.user.user_id))
        await self._check(request, mine.user.user_id, request.body.password, mine.password)

        def renew(on: Work) -> access.Principal:
            _same_password(on, mine)
            store.prove_sign_in(on.connection, on.person.sign_in_id or "", on.now_us)
            return identified(on, request.secret)

        return Reply(me(await desk.act(request, renew)))

    async def change_password(self, desk: Desk, request: Request) -> Reply:
        mine = await desk.look(request, lambda on: _account(on, on.person.user.user_id))
        await self._check(request, mine.user.user_id, request.body.current, mine.password)
        hashed = await self._hash_new(request.body.new, mine.user.name)

        def change(on: Work) -> None:
            _same_password(on, mine)
            store.set_password(on.connection, mine.user.user_id, hashed)
            store.end_sign_ins_of(on.connection, mine.user.user_id, keep=on.person.sign_in_id)

        await desk.act(request, change)
        return Reply()

    # --- all accounts ---

    async def users(self, desk: Desk, request: Request) -> Reply:
        found = await desk.look(request, lambda on: store.users(on.connection))
        return Reply(UserList(users=tuple(found)))

    async def create_user(self, desk: Desk, request: Request) -> Reply:
        # Rights first, so that a stranger cannot make the machine hash.
        await desk.look(request, lambda on: None)
        hashed = await self._hash_new(request.body.password, request.body.name)
        return Reply(
            await desk.act(
                request, lambda on: add_user(on, request.body.name, request.body.role, hashed)
            )
        )

    async def change_user(self, desk: Desk, request: Request) -> Reply:
        user_id, wanted = request.places["user_id"], request.body
        if wanted == AccountChange():
            raise ContractError("bad_record", "nothing to change")
        before = await desk.look(request, lambda on: _account(on, user_id))
        hashed = (
            None
            if wanted.password is None
            else await self._hash_new(wanted.password, before.user.name)
        )

        def change(on: Work) -> tuple[User, bool]:
            _account(on, user_id)
            on.object_id = user_id
            if wanted.role is not None:
                store.set_role(on.connection, user_id, wanted.role)
            if wanted.disabled is not None:
                store.set_disabled(on.connection, user_id, wanted.disabled)
            if hashed is not None:
                store.set_password(on.connection, user_id, hashed)
            _keep_an_administrator(on.connection)
            store.end_sign_ins_of(on.connection, user_id)
            return _account(on, user_id).user, on.person.user.user_id == user_id

        user, ended = await desk.act(request, change)
        return Reply(user, ended=ended)

    async def remove_user(self, desk: Desk, request: Request) -> Reply:
        user_id = request.places["user_id"]

        def remove(on: Work) -> bool:
            _account(on, user_id)
            on.object_id = user_id
            store.remove_user(on.connection, user_id)
            _keep_an_administrator(on.connection)
            return on.person.user.user_id == user_id

        return Reply(ended=await desk.act(request, remove))

    # --- tokens ---

    async def tokens(self, desk: Desk, request: Request) -> Reply:
        found = await desk.look(request, lambda on: store.tokens(on.connection))
        return Reply(TokenList(tokens=tuple(found)))

    async def create_token(self, desk: Desk, request: Request) -> Reply:
        wanted = request.body
        secret = access.new_secret(access.TOKEN_PREFIX)

        def create(on: Work) -> NewToken:
            held = store.tokens(on.connection)
            if len(held) >= MOST_TOKENS:
                raise ContractError("too_many")
            if any(token.name == wanted.name for token in held):
                raise ContractError("name_taken")
            made = store.add_token(
                on.connection,
                new_id(IdKind.TOKEN),
                on.person.user.user_id,
                wanted.name,
                wanted.role,
                access.digest(secret),
                now_us=on.now_us,
                expires_us=on.now_us + wanted.days * DAY,
            )
            on.object_id = made.token_id
            return NewToken(token=made, secret=secret)

        return Reply(await desk.act(request, create))

    async def remove_token(self, desk: Desk, request: Request) -> Reply:
        token_id = request.places["token_id"]

        def remove(on: Work) -> None:
            on.object_id = token_id
            if not store.remove_token(on.connection, token_id):
                raise ContractError("not_found")

        await desk.act(request, remove)
        return Reply()

    # --- on the machine itself ---

    async def administrator(self, desk: Desk, request: Request) -> Reply:
        """Add an administrator, or let one in again who has lost the password."""
        wanted = request.body
        hashed = await self._hash_new(wanted.password, wanted.name)

        def put(on: Work) -> User:
            known = store.by_name(on.connection, wanted.name)
            if known is None:
                return add_user(on, wanted.name, Role.ADMINISTRATOR, hashed)
            user_id = on.object_id = known.user.user_id
            store.set_role(on.connection, user_id, Role.ADMINISTRATOR)
            store.set_disabled(on.connection, user_id, False)
            store.set_password(on.connection, user_id, hashed)
            store.end_sign_ins_of(on.connection, user_id)
            return _account(on, user_id).user

        return Reply(await desk.act(request, put))


def identified(on: Work, secret: str | None) -> access.Principal:
    """The caller as the database has them after the change."""
    found = access.identify(
        on.connection, secret, now_us=on.now_us, idle_hours=on.settings.idle_hours
    )
    if found is None:
        raise ContractError("not_signed_in")
    return found


def _same_password(on: Work, before: store.Account) -> None:
    """The password was compared outside of this transaction; is it still that one?"""
    if _account(on, before.user.user_id).password != before.password:
        raise ContractError("sign_in_failed")


def add_user(on: Work, name: str, role: Role, hashed: str) -> User:
    if store.count(on.connection)[0] >= MOST_USERS:
        raise ContractError("too_many")
    if store.by_name(on.connection, name) is not None:
        raise ContractError("name_taken")
    user_id = on.object_id = new_id(IdKind.USER)
    store.add_user(on.connection, user_id, name, role, hashed, on.now_us)
    return _account(on, user_id).user
