"""Decoders as they were set up, and what they understood."""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterable
from typing import Final

import msgspec

from ..contracts import ContractError, DecoderInstance, DecoderResult, IdKind, decode, encode
from ..interface.decoders import ResultQuery
from .heard import Table
from .times import as_us, as_us_or_none

#: So many are about 250 MB.
TABLE: Final = Table("results", "result_id", IdKind.RESULT, most=400_000)

# --- in the file of what somebody decided ---


def rows(connection: sqlite3.Connection) -> list[DecoderInstance]:
    """All decoders, the oldest first. One that this program cannot read is left out."""
    found = list[DecoderInstance]()
    for row in connection.execute("SELECT record FROM decoders ORDER BY decoder_id"):
        try:
            found.append(decode(DecoderInstance, row["record"]))
        except ContractError:
            continue
    return found


def put(connection: sqlite3.Connection, one: DecoderInstance) -> None:
    connection.execute(
        "INSERT INTO decoders VALUES (?, ?, ?) "
        "ON CONFLICT (decoder_id) DO UPDATE SET record = excluded.record",
        (one.decoder_id, one.device_id, encode(one).decode()),
    )


def remove(connection: sqlite3.Connection, decoder_id: str) -> bool:
    """Gives whether there was one."""
    done = connection.execute("DELETE FROM decoders WHERE decoder_id = ?", (decoder_id,))
    return done.rowcount > 0


def own_key(connection: sqlite3.Connection, name: str) -> bytes:
    """The key of this name. It is made the first time."""
    connection.execute(
        "INSERT INTO own_keys VALUES (?, ?) ON CONFLICT (name) DO NOTHING",
        (name, secrets.token_bytes(32)),
    )
    row = connection.execute("SELECT value FROM own_keys WHERE name = ?", (name,)).fetchone()
    return bytes(row["value"])


# --- in the file of what was heard ---


def save(connection: sqlite3.Connection, results: Iterable[DecoderResult]) -> None:
    connection.executemany(
        "INSERT INTO results VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (result_id) DO NOTHING",
        [
            (
                one.result_id,
                one.device_id,
                one.decoder_id,
                one.subject_kind,
                one.subject,
                as_us(one.heard_at),
                encode(one).decode(),
            )
            for one in results
        ],
    )


#: What a query can ask for. See :mod:`.signals`.
_WANTED: Final = {
    "before": "result_id < :before",
    "after": "result_id > :after",
    "device_id": "device_id = :device_id",
    "decoder_id": "decoder_id = :decoder_id",
    "subject_kind": "subject_kind = :subject_kind",
    "subject": "subject = :subject",
    "since": "heard_us >= :since",
    "until": "heard_us < :until",
}


def page(connection: sqlite3.Connection, query: ResultQuery) -> list[DecoderResult]:
    """What fits the query, the newest first, or the oldest first after a given one."""
    values = {
        **msgspec.structs.asdict(query),
        "since": as_us_or_none(query.since),
        "until": as_us_or_none(query.until),
    }
    wanted = [text for name, text in _WANTED.items() if values[name] is not None]
    found = connection.execute(
        f"SELECT record FROM results WHERE {' AND '.join(['TRUE', *wanted])} "  # nosec B608
        f"ORDER BY result_id {'DESC' if query.after is None else 'ASC'} LIMIT :limit",
        values,
    )
    return [decode(DecoderResult, row["record"]) for row in found]
