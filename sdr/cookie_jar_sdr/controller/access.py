"""Who is asking, and whether they may."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from typing import Final, NamedTuple

from ..contracts import ContractError
from ..interface import Role, User
from ..interface.operations import Operation
from ..store import accounts
from ..store.times import DAY, HOUR, MINUTE

#: A sign-in ends then, however much it is used.
LONGEST_SIGN_IN_US: Final = 30 * DAY
#: How long the password holds for powerful actions.
PROOF_US: Final = 5 * MINUTE
#: The last use is written this often at most, not with each request.
_TOUCH_US: Final = MINUTE

SIGN_IN_PREFIX: Final = "cjs_"
TOKEN_PREFIX: Final = "cjt_"  # nosec B105 - the start of a token, not a token


class Principal(NamedTuple):
    """Who is asking, once that is known."""

    user: User
    role: Role
    expires_us: int
    sign_in_id: str | None = None
    token_id: str | None = None
    proved_us: int | None = None
    used_us: int = 0

    @property
    def actor(self) -> str:
        """How the audit log names them."""
        return self.token_id or self.user.user_id

    def worth_a_touch(self, now_us: int) -> bool:
        """Whether the last use that is stored is a while ago."""
        return now_us - self.used_us >= _TOUCH_US

    @property
    def proof_ends_us(self) -> int | None:
        return None if self.proved_us is None else self.proved_us + PROOF_US


def new_secret(prefix: str) -> str:
    """A key that nobody can guess. The prefix lets secret scanners find it."""
    return prefix + secrets.token_urlsafe(32)


def digest(secret: str) -> bytes:
    """What is stored in the place of a key."""
    return hashlib.sha256(secret.encode("utf-8", "surrogatepass")).digest()


def identify(
    connection: sqlite3.Connection, secret: str | None, *, now_us: int, idle_hours: int
) -> Principal | None:
    """The person or the token behind a key, if the key is still good."""
    if secret is None:
        return None
    if secret.startswith(TOKEN_PREFIX):
        return _token(connection, secret, now_us)
    found = accounts.sign_in(connection, digest(secret))
    if (
        found is None
        or found.user.disabled
        or found.expires_us <= now_us
        or found.used_us + idle_hours * HOUR <= now_us
    ):
        return None
    return Principal(
        user=found.user,
        role=found.user.role,
        expires_us=found.expires_us,
        sign_in_id=found.sign_in_id,
        proved_us=found.proved_us or None,
        used_us=found.used_us,
    )


def _token(connection: sqlite3.Connection, secret: str, now_us: int) -> Principal | None:
    held = accounts.token(connection, digest(secret))
    if held is None or held.user.disabled or held.expires_us <= now_us:
        return None
    # A token never has more rights than its owner has today.
    role = held.token.role if held.user.role.includes(held.token.role) else held.user.role
    return Principal(
        user=held.user,
        role=role,
        expires_us=held.expires_us,
        token_id=held.token.token_id,
        used_us=held.used_us or 0,
    )


def touch(connection: sqlite3.Connection, principal: Principal, now_us: int) -> None:
    """Remember that this sign-in or token was used."""
    if principal.token_id is not None:
        accounts.touch_token(connection, principal.token_id, now_us)
    elif principal.sign_in_id is not None:
        accounts.touch_sign_in(connection, principal.sign_in_id, principal.user.user_id, now_us)


def admit(operation: Operation, principal: Principal | None, *, now_us: int) -> None:
    """Refuse whoever may not do this."""
    if operation.role is None:
        return
    if principal is None:
        raise ContractError("not_signed_in")
    if not principal.role.includes(operation.role):
        raise ContractError("not_allowed", f"needs the role {operation.role.value}")
    if principal.token_id is not None and not operation.token:
        raise ContractError("not_allowed", "not with a token")
    if operation.proof:
        need_proof(principal, now_us=now_us)


def need_proof(principal: Principal, *, now_us: int) -> None:
    """Refuse a program, and a person whose password was given too long ago."""
    if principal.token_id is not None:
        raise ContractError("not_allowed", "not with a token")
    if (principal.proof_ends_us or 0) <= now_us:
        raise ContractError("password_needed")
