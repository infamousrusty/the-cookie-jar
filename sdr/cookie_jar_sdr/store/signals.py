"""The signals that were heard. They are in the file for the history."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Final

import msgspec

from ..contracts import IdKind, SignalEvent, decode, encode
from ..interface.scans import EventQuery
from .heard import Table
from .times import as_us, as_us_or_none

#: So many are about 200 MB.
TABLE: Final = Table("signals", "event_id", IdKind.EVENT, most=250_000)


def save(connection: sqlite3.Connection, events: Iterable[SignalEvent]) -> None:
    """Store signals as they are now. One that has ended stays as it is, and one scan
    changes nothing of what another has heard."""
    connection.executemany(
        "INSERT INTO signals VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (event_id) DO UPDATE "
        "SET frequency_hz = excluded.frequency_hz, heard_us = excluded.heard_us, "
        "ended_us = excluded.ended_us, record = excluded.record "
        "WHERE signals.ended_us IS NULL AND signals.job_id IS excluded.job_id",
        [
            (
                event.event_id,
                event.device_id,
                event.job_id,
                event.frequency_hz,
                as_us(event.started_at),
                as_us(event.last_heard_at),
                as_us_or_none(event.ended_at),
                encode(event).decode(),
            )
            for event in events
        ],
    )


#: What a query can ask for, as SQLite is asked for it. Only what is asked for is in the
#: question, because an index is not used otherwise.
_WANTED: Final = {
    "before": "event_id < :before",
    "device_id": "device_id = :device_id",
    "job_id": "job_id = :job_id",
    "low_hz": "frequency_hz >= :low_hz",
    "high_hz": "frequency_hz <= :high_hz",
    "since": "(heard_us >= :since OR ended_us IS NULL)",
    "until": "started_us < :until",
}


def page(connection: sqlite3.Connection, query: EventQuery) -> list[SignalEvent]:
    """What fits the query, the newest first."""
    values = {
        **msgspec.structs.asdict(query),
        "since": as_us_or_none(query.since),
        "until": as_us_or_none(query.until),
    }
    wanted = [text for name, text in _WANTED.items() if values[name] is not None]
    found = connection.execute(
        f"SELECT record FROM signals WHERE {' AND '.join(['TRUE', *wanted])} "  # nosec B608
        "ORDER BY event_id DESC LIMIT :limit",
        values,
    )
    return [decode(SignalEvent, row["record"]) for row in found]


def end_open(connection: sqlite3.Connection) -> int:
    """End what nobody listens to since the controller has stopped."""
    found = connection.execute("SELECT record FROM signals WHERE ended_us IS NULL").fetchall()
    save(connection, [cut(decode(SignalEvent, row["record"])) for row in found])
    return len(found)


def cut(event: SignalEvent) -> SignalEvent:
    """The signal as it is once nobody listens any more."""
    return msgspec.structs.replace(event, ended_at=event.last_heard_at, cut_end=True)
