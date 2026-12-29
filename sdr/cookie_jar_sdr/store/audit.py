"""The audit log in the database."""

from __future__ import annotations

import sqlite3
from typing import Final

from ..contracts import AuditEvent, IdKind, Outcome, new_id
from .times import as_time, now_us

#: The actor of what is done on the machine itself.
LOCAL: Final = "sdrctl"


def add(
    connection: sqlite3.Connection,
    *,
    at_us: int,
    actor: str,
    action: str,
    object_id: str = "",
    outcome: Outcome = Outcome.DONE,
    code: str | None = None,
    address: str = "",
) -> None:
    connection.execute(
        "INSERT INTO audit VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (new_id(IdKind.AUDIT), at_us, actor, action, object_id, outcome.value, code, address),
    )


def add_local(connection: sqlite3.Connection, action: str) -> None:
    """An entry about the database itself, made while no controller runs."""
    add(connection, at_us=now_us(), actor=LOCAL, action=action)


def page(connection: sqlite3.Connection, before: str | None, limit: int) -> list[AuditEvent]:
    """Entries before this one, newest first."""
    rows = connection.execute(
        "SELECT * FROM audit WHERE :before IS NULL OR audit_id < :before "
        "ORDER BY audit_id DESC LIMIT :most",
        {"before": before, "most": limit},
    )
    return [
        AuditEvent(
            audit_id=row["audit_id"],
            at=as_time(row["at_us"]),
            actor=row["actor"],
            action=row["action"],
            object_id=row["object_id"],
            outcome=Outcome(row["outcome"]),
            code=row["code"],
            address=row["address"],
        )
        for row in rows
    ]


def forget(connection: sqlite3.Connection, before_us: int) -> int:
    """Delete what is older. The ids sort by time, but only the time counts."""
    return connection.execute("DELETE FROM audit WHERE at_us < ?", (before_us,)).rowcount
