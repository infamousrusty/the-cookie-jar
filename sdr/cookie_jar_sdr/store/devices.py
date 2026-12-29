"""Radios and the sessions on them."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Any, Final, NamedTuple

import msgspec

from ..contracts import (
    ContractError,
    DeviceCapabilities,
    FoundRadio,
    ReceiverSession,
    SessionState,
    decode,
    encode,
)
from .times import as_time, as_us


class Service(StrEnum):
    """What an administrator has decided about a radio."""

    #: Nothing yet.
    FOUND = "found"
    ENABLED = "enabled"
    DISABLED = "disabled"


class DeviceRow(NamedTuple):
    """A radio as it is stored. Whether it is connected is not known here."""

    device_id: str
    node_id: str
    found: FoundRadio
    service: Service
    driver: str
    name: str
    model: str
    antenna: str
    capabilities: DeviceCapabilities | None
    created_us: int
    seen_us: int | None


def _device(row: sqlite3.Row) -> DeviceRow:
    held = row["capabilities"]
    try:
        capabilities = None if held is None else decode(DeviceCapabilities, held)
    except ContractError:
        # Stored by another version. The radio says it again when it is opened.
        capabilities = None
    return DeviceRow(
        row["device_id"],
        row["node_id"],
        decode(FoundRadio, row["found"]),
        Service(row["service"]),
        row["driver"],
        row["name"],
        row["model"],
        row["antenna"],
        capabilities,
        row["created_us"],
        row["seen_us"],
    )


def rows(connection: sqlite3.Connection) -> list[DeviceRow]:
    return [_device(r) for r in connection.execute("SELECT * FROM devices ORDER BY created_us")]


def by_id(connection: sqlite3.Connection, device_id: str) -> DeviceRow | None:
    row = connection.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
    return None if row is None else _device(row)


def add(connection: sqlite3.Connection, device: DeviceRow) -> None:
    connection.execute(
        f"INSERT INTO devices ({', '.join(DeviceRow._fields)}) "  # nosec B608 - our own names
        f"VALUES ({', '.join('?' * len(DeviceRow._fields))})",
        [_stored(value) for value in device],
    )


#: What can change of a radio once it is known.
CHANGEABLE: Final = frozenset(
    {"found", "service", "driver", "name", "model", "antenna", "capabilities", "seen_us"}
)


def change(
    connection: sqlite3.Connection, device_id: str, fields: Mapping[str, Any]
) -> DeviceRow | None:
    """Store these fields and nothing else, and give the row as it is now."""
    if not CHANGEABLE.issuperset(fields):
        raise ValueError(f"not a field that changes: {sorted(fields)}")
    if fields:
        connection.execute(
            f"UPDATE devices SET {', '.join(f'{name} = ?' for name in fields)} "  # nosec B608
            "WHERE device_id = ?",
            [*(_stored(value) for value in fields.values()), device_id],
        )
    return by_id(connection, device_id)


def _stored(value: Any) -> Any:
    if isinstance(value, msgspec.Struct):
        return encode(value).decode()
    return value.value if isinstance(value, StrEnum) else value


def remove(connection: sqlite3.Connection, device_id: str) -> None:
    connection.execute("DELETE FROM devices WHERE device_id = ?", (device_id,))


def forget_found(connection: sqlite3.Connection, before_us: int) -> list[str]:
    """Remove radios that nobody put into service and that were not seen for long."""
    return [
        row["device_id"]
        for row in connection.execute(
            "DELETE FROM devices WHERE service = 'found' AND coalesce(seen_us, created_us) < ? "
            "RETURNING device_id",
            (before_us,),
        ).fetchall()
    ]


def make_room(connection: sqlite3.Connection, ids: Iterable[str]) -> list[str]:
    """Remove those of these radios that nobody has put into service."""
    return [
        device_id
        for device_id in ids
        if connection.execute(
            "DELETE FROM devices WHERE device_id = ? AND service = 'found'", (device_id,)
        ).rowcount
    ]


# --- sessions ---


def save_session(connection: sqlite3.Connection, session: ReceiverSession) -> None:
    connection.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?) ON CONFLICT (session_id) "
        "DO UPDATE SET ended_us = excluded.ended_us, record = excluded.record",
        (
            session.session_id,
            session.device_id,
            as_us(session.started_at),
            None if session.ended_at is None else as_us(session.ended_at),
            encode(session).decode(),
        ),
    )


def sessions(
    connection: sqlite3.Connection, before: str | None, device_id: str | None, limit: int
) -> list[ReceiverSession]:
    """Sessions before this one, newest first."""
    found = connection.execute(
        "SELECT record FROM sessions WHERE (:before IS NULL OR session_id < :before) "
        "AND (:device IS NULL OR device_id = :device) ORDER BY session_id DESC LIMIT :most",
        {"before": before, "device": device_id, "most": limit},
    )
    return [decode(ReceiverSession, row["record"]) for row in found]


def end_open_sessions(connection: sqlite3.Connection, now_us: int, error: str) -> int:
    """End what was open when the controller stopped without a word."""
    open_ones = connection.execute("SELECT record FROM sessions WHERE ended_us IS NULL").fetchall()
    for row in open_ones:
        session = decode(ReceiverSession, row["record"])
        save_session(
            connection,
            msgspec.structs.replace(
                session,
                state=SessionState.FAILED,
                error=error,
                ended_at=max(as_time(now_us), session.started_at),
            ),
        )
    return len(open_ones)


def forget_sessions(connection: sqlite3.Connection, before_us: int) -> int:
    return connection.execute("DELETE FROM sessions WHERE ended_us < ?", (before_us,)).rowcount
