"""Accounts, sign-ins and tokens in the database."""

from __future__ import annotations

import sqlite3
from typing import NamedTuple

from ..interface.accounts import Role, Token, User
from .times import as_time, as_time_or_none


class Account(NamedTuple):
    """An account with the hash of its password. Never leaves the controller."""

    user: User
    password: str


class SignedIn(NamedTuple):
    """A sign-in and its account."""

    sign_in_id: str
    user: User
    used_us: int
    expires_us: int
    proved_us: int


class HeldToken(NamedTuple):
    """A token and the account that owns it."""

    token: Token
    user: User
    used_us: int | None
    expires_us: int


def _user(row: sqlite3.Row) -> User:
    return User(
        user_id=row["user_id"],
        name=row["user_name"],
        role=Role(row["user_role"]),
        disabled=bool(row["disabled"]),
        created_at=as_time(row["user_created_us"]),
        last_used_at=as_time_or_none(row["user_used_us"]),
    )


_USER = (
    "users.user_id, users.name AS user_name, users.role AS user_role, users.disabled, "
    "users.created_us AS user_created_us, users.used_us AS user_used_us"
)


# --- accounts ---


def users(connection: sqlite3.Connection) -> list[User]:
    return [_user(row) for row in connection.execute(f"SELECT {_USER} FROM users ORDER BY name")]  # nosec B608  # nosemgrep


def _account(connection: sqlite3.Connection, column: str, value: str) -> Account | None:
    row = connection.execute(  # nosemgrep
        f"SELECT {_USER}, users.password FROM users WHERE {column} = ?",  # nosec B608
        (value,),
    ).fetchone()
    return None if row is None else Account(_user(row), row["password"])


def by_name(connection: sqlite3.Connection, name: str) -> Account | None:
    return _account(connection, "name", name)


def by_id(connection: sqlite3.Connection, user_id: str) -> Account | None:
    return _account(connection, "user_id", user_id)


def add_user(
    connection: sqlite3.Connection, user_id: str, name: str, role: Role, password: str, now_us: int
) -> None:
    connection.execute(
        "INSERT INTO users (user_id, name, role, password, created_us) VALUES (?, ?, ?, ?, ?)",
        (user_id, name, role.value, password, now_us),
    )


def user_of_person(connection: sqlite3.Connection, person_id: str) -> str | None:
    """The account of somebody whom Home Assistant knows by this id."""
    row = connection.execute(
        "SELECT user_id FROM people WHERE person_id = ?", (person_id,)
    ).fetchone()
    return None if row is None else str(row["user_id"])


def add_person(connection: sqlite3.Connection, person_id: str, user_id: str) -> None:
    connection.execute("INSERT INTO people VALUES (?, ?)", (person_id, user_id))


def set_name(connection: sqlite3.Connection, user_id: str, name: str) -> None:
    connection.execute("UPDATE users SET name = ? WHERE user_id = ?", (name, user_id))


def set_role(connection: sqlite3.Connection, user_id: str, role: Role) -> None:
    connection.execute("UPDATE users SET role = ? WHERE user_id = ?", (role.value, user_id))


def set_disabled(connection: sqlite3.Connection, user_id: str, disabled: bool) -> None:
    connection.execute("UPDATE users SET disabled = ? WHERE user_id = ?", (int(disabled), user_id))


def set_password(connection: sqlite3.Connection, user_id: str, password: str) -> None:
    connection.execute("UPDATE users SET password = ? WHERE user_id = ?", (password, user_id))


def remove_user(connection: sqlite3.Connection, user_id: str) -> None:
    connection.execute("DELETE FROM users WHERE user_id = ?", (user_id,))


def count(connection: sqlite3.Connection) -> tuple[int, int]:
    """How many accounts there are, and how many administrators who can sign in."""
    row = connection.execute(
        "SELECT count(*), count(*) FILTER (WHERE role = 'administrator' AND disabled = 0) "
        "FROM users"
    ).fetchone()
    return int(row[0]), int(row[1])


# --- sign-ins ---


def sign_in(connection: sqlite3.Connection, secret: bytes) -> SignedIn | None:
    row = connection.execute(
        f"SELECT {_USER}, sign_in_id, sign_ins.used_us, sign_ins.expires_us, proved_us "  # nosec B608
        "FROM sign_ins JOIN users USING (user_id) WHERE secret = ?",
        (secret,),
    ).fetchone()
    if row is None:
        return None
    return SignedIn(
        row["sign_in_id"], _user(row), row["used_us"], row["expires_us"], row["proved_us"]
    )


def add_sign_in(
    connection: sqlite3.Connection,
    sign_in_id: str,
    user_id: str,
    secret: bytes,
    *,
    now_us: int,
    expires_us: int,
    most: int,
    proved: bool = True,
) -> None:
    """Add a sign-in. The oldest of the account end if there are too many. ``proved`` says
    whether somebody has just given their password for it.

    The new one stays whatever the clock says, or a clock that was ahead for a while
    would let nobody in afterwards.
    """
    connection.execute(
        "INSERT INTO sign_ins VALUES (?, ?, ?, ?, ?, ?, ?)",
        (sign_in_id, user_id, secret, now_us, now_us, expires_us, now_us if proved else 0),
    )
    connection.execute(
        "DELETE FROM sign_ins WHERE user_id = :user AND sign_in_id NOT IN (SELECT sign_in_id "
        "FROM sign_ins WHERE user_id = :user ORDER BY sign_in_id = :new DESC, created_us DESC "
        "LIMIT :most)",
        {"user": user_id, "new": sign_in_id, "most": most},
    )
    connection.execute("UPDATE users SET used_us = ? WHERE user_id = ?", (now_us, user_id))


def touch_sign_in(
    connection: sqlite3.Connection, sign_in_id: str, user_id: str, now_us: int
) -> None:
    connection.execute("UPDATE sign_ins SET used_us = ? WHERE sign_in_id = ?", (now_us, sign_in_id))
    connection.execute("UPDATE users SET used_us = ? WHERE user_id = ?", (now_us, user_id))


def prove_sign_in(connection: sqlite3.Connection, sign_in_id: str, now_us: int) -> None:
    connection.execute(
        "UPDATE sign_ins SET proved_us = ? WHERE sign_in_id = ?", (now_us, sign_in_id)
    )


def end_sign_in(connection: sqlite3.Connection, sign_in_id: str) -> None:
    connection.execute("DELETE FROM sign_ins WHERE sign_in_id = ?", (sign_in_id,))


def end_sign_ins_of(
    connection: sqlite3.Connection, user_id: str, *, keep: str | None = None
) -> None:
    connection.execute(
        "DELETE FROM sign_ins WHERE user_id = ? AND sign_in_id IS NOT ?", (user_id, keep)
    )


def forget_sign_ins(connection: sqlite3.Connection, *, now_us: int, idle_us: int) -> int:
    return connection.execute(
        "DELETE FROM sign_ins WHERE expires_us <= ? OR used_us <= ?", (now_us, now_us - idle_us)
    ).rowcount


# --- tokens ---

_TOKEN = (  # nosec B105 - names of columns
    "tokens.token_id, tokens.name, tokens.user_id AS owner, tokens.role, tokens.created_us, "
    "tokens.used_us, tokens.expires_us"
)


def _token(row: sqlite3.Row) -> Token:
    return Token(
        token_id=row["token_id"],
        name=row["name"],
        owner=row["owner"],
        role=Role(row["role"]),
        created_at=as_time(row["created_us"]),
        expires_at=as_time(row["expires_us"]),
        last_used_at=as_time_or_none(row["used_us"]),
    )


def tokens(connection: sqlite3.Connection) -> list[Token]:
    return [_token(row) for row in connection.execute(f"SELECT {_TOKEN} FROM tokens ORDER BY name")]  # nosec B608  # nosemgrep


def token(connection: sqlite3.Connection, secret: bytes) -> HeldToken | None:
    row = connection.execute(  # nosemgrep
        f"SELECT {_TOKEN}, {_USER} FROM tokens JOIN users USING (user_id) WHERE secret = ?",  # nosec B608
        (secret,),
    ).fetchone()
    if row is None:
        return None
    return HeldToken(_token(row), _user(row), row["used_us"], row["expires_us"])


def add_token(
    connection: sqlite3.Connection,
    token_id: str,
    user_id: str,
    name: str,
    role: Role,
    secret: bytes,
    *,
    now_us: int,
    expires_us: int,
) -> Token:
    connection.execute(
        "INSERT INTO tokens VALUES (?, ?, ?, ?, ?, ?, NULL, ?)",
        (token_id, user_id, name, role.value, secret, now_us, expires_us),
    )
    return Token(
        token_id=token_id,
        name=name,
        owner=user_id,
        role=role,
        created_at=as_time(now_us),
        expires_at=as_time(expires_us),
    )


def touch_token(connection: sqlite3.Connection, token_id: str, now_us: int) -> None:
    connection.execute("UPDATE tokens SET used_us = ? WHERE token_id = ?", (now_us, token_id))


def remove_token(connection: sqlite3.Connection, token_id: str) -> bool:
    return connection.execute("DELETE FROM tokens WHERE token_id = ?", (token_id,)).rowcount == 1
