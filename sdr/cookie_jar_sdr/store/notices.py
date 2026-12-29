"""Which notices were accepted, in which version, when and by whom."""

from __future__ import annotations

import sqlite3

from ..interface.notices import Acceptance
from .times import as_time


def accepted(connection: sqlite3.Connection, name: str) -> Acceptance | None:
    """The last time that this notice was accepted, in whatever version."""
    row = connection.execute("SELECT * FROM notices WHERE name = ?", (name,)).fetchone()
    if row is None:
        return None
    return Acceptance(
        version=row["version"],
        at=as_time(row["accepted_us"]),
        user_id=row["user_id"],
        user_name=row["user_name"],
    )


def accept(
    connection: sqlite3.Connection,
    name: str,
    version: int,
    at_us: int,
    *,
    user_id: str,
    user_name: str,
) -> None:
    connection.execute(
        "INSERT OR REPLACE INTO notices VALUES (?, ?, ?, ?, ?)",
        (name, version, at_us, user_id, user_name),
    )


def withdraw(connection: sqlite3.Connection, name: str) -> bool:
    """Gives whether it was accepted."""
    return connection.execute("DELETE FROM notices WHERE name = ?", (name,)).rowcount > 0
