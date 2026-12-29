"""What is known of each recording. The files are in :mod:`.tapes`."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import NamedTuple

import msgspec

from ..contracts import Recording, RecordingState, decode, encode
from ..interface.recordings import RecordingQuery
from .times import as_us


class Row(NamedTuple):
    """A recording, and the account that has started it."""

    recording: Recording
    user_id: str | None


def _row(row: sqlite3.Row) -> Row:
    return Row(decode(Recording, row["record"]), row["user_id"])


def add(connection: sqlite3.Connection, recording: Recording, user_id: str | None) -> None:
    connection.execute(
        "INSERT INTO recordings VALUES (?, ?, ?, ?, ?, ?)",
        (
            recording.recording_id,
            recording.device_id,
            user_id,
            as_us(recording.started_at),
            as_us(recording.delete_after),
            encode(recording).decode(),
        ),
    )


def save(connection: sqlite3.Connection, recordings: Iterable[Recording]) -> None:
    """Store how recordings are. One that is deleted stays that."""
    connection.executemany(
        "UPDATE recordings SET record = ?, delete_us = ? "
        "WHERE recording_id = ? AND delete_us IS NOT NULL",
        [
            (
                encode(one).decode(),
                None if one.state is RecordingState.DELETED else as_us(one.delete_after),
                one.recording_id,
            )
            for one in recordings
        ],
    )


def by_id(connection: sqlite3.Connection, recording_id: str) -> Row | None:
    row = connection.execute(
        "SELECT record, user_id FROM recordings WHERE recording_id = ?", (recording_id,)
    ).fetchone()
    return None if row is None else _row(row)


def there(connection: sqlite3.Connection) -> list[Recording]:
    """All whose files are not deleted."""
    found = connection.execute("SELECT * FROM recordings WHERE delete_us IS NOT NULL")
    return [_row(row).recording for row in found]


def too_old(connection: sqlite3.Connection, now_us: int, longest_us: int) -> list[Recording]:
    """Those whose file has to go: its time is over, or it is older than any may be now."""
    found = connection.execute(
        "SELECT record, user_id FROM recordings WHERE delete_us IS NOT NULL "
        "AND (delete_us <= ? OR started_us <= ?)",
        (now_us, now_us - longest_us),
    )
    return [_row(row).recording for row in found]


_WANTED = {
    "before": "recording_id < :before",
    "device_id": "device_id = :device_id",
    "recording_id": "recording_id = :recording_id",
}


def page(connection: sqlite3.Connection, query: RecordingQuery) -> list[Recording]:
    """What fits the query, the newest first."""
    values = msgspec.structs.asdict(query)
    wanted = [text for name, text in _WANTED.items() if values[name] is not None]
    if not query.deleted:
        wanted.append("delete_us IS NOT NULL")
    found = connection.execute(
        f"SELECT record, user_id FROM recordings WHERE {' AND '.join(['TRUE', *wanted])} "  # nosec B608
        "ORDER BY recording_id DESC LIMIT :limit",
        values,
    )
    return [_row(row).recording for row in found]


def forget(connection: sqlite3.Connection, before_us: int) -> int:
    """Forget those from before this time whose files are gone."""
    return connection.execute(
        "DELETE FROM recordings WHERE delete_us IS NULL AND started_us < ?", (before_us,)
    ).rowcount
