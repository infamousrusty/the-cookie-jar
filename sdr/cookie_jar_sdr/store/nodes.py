"""Nodes, the codes by which they join, and numbers that only rise."""

from __future__ import annotations

import sqlite3
from enum import StrEnum
from typing import NamedTuple

from ..contracts import IdKind, NodeKind, new_id

#: Named so that nobody takes it for a remote one.
LOCAL_NAME = "This machine"


class Admission(StrEnum):
    """Whether a node may work."""

    PENDING = "pending"
    ADMITTED = "admitted"
    REVOKED = "revoked"


class NodeRow(NamedTuple):
    """A node as it is stored. Whether it is connected is not known here."""

    node_id: str
    name: str
    kind: NodeKind
    admission: Admission
    software: str
    machine: str
    created_us: int
    seen_us: int | None


_NODE = "node_id, name, kind, admission, software, machine, created_us, seen_us"


def _node(row: sqlite3.Row) -> NodeRow:
    return NodeRow(
        row["node_id"],
        row["name"],
        NodeKind(row["kind"]),
        Admission(row["admission"]),
        row["software"],
        row["machine"],
        row["created_us"],
        row["seen_us"],
    )


def rows(connection: sqlite3.Connection) -> list[NodeRow]:
    return [_node(r) for r in connection.execute(f"SELECT {_NODE} FROM nodes ORDER BY created_us")]  # nosec B608  # nosemgrep


def by_id(connection: sqlite3.Connection, node_id: str) -> NodeRow | None:
    row = connection.execute(  # nosemgrep
        f"SELECT {_NODE} FROM nodes WHERE node_id = ?",  # nosec B608
        (node_id,),
    ).fetchone()
    return None if row is None else _node(row)


def by_secret(connection: sqlite3.Connection, secret: bytes) -> NodeRow | None:
    row = connection.execute(  # nosemgrep
        f"SELECT {_NODE} FROM nodes WHERE secret = ?",  # nosec B608
        (secret,),
    ).fetchone()
    return None if row is None else _node(row)


def local(connection: sqlite3.Connection, now_us: int) -> str:
    """The id of the machine itself, which is a node from the first start on."""
    found = connection.execute("SELECT node_id FROM nodes WHERE kind = 'local'").fetchone()
    if found is not None:
        return str(found["node_id"])
    node_id = new_id(IdKind.NODE)
    connection.execute(
        "INSERT INTO nodes (node_id, name, kind, admission, created_us) VALUES (?, ?, ?, ?, ?)",
        (node_id, LOCAL_NAME, NodeKind.LOCAL.value, Admission.ADMITTED.value, now_us),
    )
    return node_id


def add_remote(
    connection: sqlite3.Connection,
    name: str,
    secret: bytes,
    *,
    software: str,
    machine: str,
    now_us: int,
) -> NodeRow:
    """A node that has a key and waits for an administrator."""
    node = NodeRow(
        new_id(IdKind.NODE),
        name,
        NodeKind.REMOTE,
        Admission.PENDING,
        software,
        machine,
        now_us,
        None,
    )
    connection.execute(
        "INSERT INTO nodes (node_id, name, kind, admission, secret, software, machine, "
        "created_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            *(node.node_id, name, node.kind.value, node.admission.value),
            *(secret, software, machine, now_us),
        ),
    )
    return node


def set_name(connection: sqlite3.Connection, node_id: str, name: str) -> None:
    connection.execute("UPDATE nodes SET name = ? WHERE node_id = ?", (name, node_id))


def admit(connection: sqlite3.Connection, node_id: str) -> None:
    connection.execute(
        "UPDATE nodes SET admission = ? WHERE node_id = ?", (Admission.ADMITTED.value, node_id)
    )


def revoke(connection: sqlite3.Connection, node_id: str) -> None:
    """Shut a node out. Its key is forgotten, so no mistake can let it in again."""
    connection.execute(
        "UPDATE nodes SET admission = ?, secret = NULL WHERE node_id = ?",
        (Admission.REVOKED.value, node_id),
    )


def doubt_all(connection: sqlite3.Connection) -> None:
    """Every remote node waits for an administrator again, and no code opens anything."""
    connection.execute(
        "UPDATE nodes SET admission = ? WHERE kind = 'remote' AND admission = ?",
        (Admission.PENDING.value, Admission.ADMITTED.value),
    )
    connection.execute("DELETE FROM enrolments")


def seen(
    connection: sqlite3.Connection, node_id: str, software: str, machine: str, now_us: int
) -> None:
    connection.execute(
        "UPDATE nodes SET software = ?, machine = ?, seen_us = ? WHERE node_id = ?",
        (software, machine, now_us, node_id),
    )


def remove(connection: sqlite3.Connection, node_id: str) -> None:
    connection.execute("DELETE FROM nodes WHERE node_id = ?", (node_id,))


# --- joining ---


def add_enrolment(
    connection: sqlite3.Connection, secret: bytes, name: str, expires_us: int
) -> None:
    connection.execute("INSERT INTO enrolments VALUES (?, ?, ?)", (secret, name, expires_us))


def count_enrolments(connection: sqlite3.Connection) -> int:
    return int(connection.execute("SELECT count(*) FROM enrolments").fetchone()[0])


def use_enrolment(connection: sqlite3.Connection, secret: bytes, now_us: int) -> str | None:
    """The name for the new node, once. Whoever comes second finds nothing."""
    row = connection.execute(
        "DELETE FROM enrolments WHERE secret = ? AND expires_us > ? RETURNING name",
        (secret, now_us),
    ).fetchone()
    return None if row is None else str(row["name"])


def forget_enrolments(connection: sqlite3.Connection, now_us: int) -> None:
    connection.execute("DELETE FROM enrolments WHERE expires_us <= ?", (now_us,))


# --- numbers that only rise ---


def raise_term(connection: sqlite3.Connection) -> int:
    """The next term, higher than any before."""
    row = connection.execute(
        "INSERT INTO counters VALUES ('term', 1) ON CONFLICT (name) "
        "DO UPDATE SET value = value + 1 RETURNING value"
    ).fetchone()
    return int(row["value"])
