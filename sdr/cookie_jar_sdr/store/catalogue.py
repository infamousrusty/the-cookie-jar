"""Bookmarks, band plans and scan profiles. Each is one whole record."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Final

import msgspec

from ..contracts import (
    BandPlan,
    Contract,
    ContractError,
    FrequencyBookmark,
    ScanProfile,
    decode,
    encode,
)

_KINDS: Final[dict[type[Contract], str]] = {
    FrequencyBookmark: "bookmark",
    BandPlan: "band_plan",
    ScanProfile: "scan_profile",
}


def rows[C: Contract](connection: sqlite3.Connection, kind: type[C]) -> list[C]:
    """All records of this kind, in no order that means something."""
    found = connection.execute("SELECT record FROM catalogue WHERE kind = ?", (_KINDS[kind],))
    # They were checked in every way when they were stored. Here there can be thousands.
    known = msgspec.json.Decoder(kind)
    try:
        return [known.decode(row["record"]) for row in found]
    except msgspec.MsgspecError:
        raise ContractError("internal_error", f"a stored {_KINDS[kind]} is damaged") from None


def by_id[C: Contract](connection: sqlite3.Connection, kind: type[C], record_id: str) -> C | None:
    row = connection.execute(
        "SELECT record FROM catalogue WHERE kind = ? AND record_id = ?", (_KINDS[kind], record_id)
    ).fetchone()
    return None if row is None else decode(kind, row["record"])


def count(connection: sqlite3.Connection, kind: type[Contract]) -> int:
    row = connection.execute("SELECT count(*) FROM catalogue WHERE kind = ?", (_KINDS[kind],))
    return int(row.fetchone()[0])


def put(
    connection: sqlite3.Connection, record_id: str, record: Contract, uses: Iterable[str] = ()
) -> bool:
    """Store a record, new or in place of the one with this id. Gives whether all that it
    needs is there; if not, the change must not be kept."""
    connection.execute(
        "INSERT INTO catalogue VALUES (?, ?, ?) "
        "ON CONFLICT (record_id) DO UPDATE SET record = excluded.record",
        (record_id, _KINDS[type(record)], encode(record).decode()),
    )
    connection.execute("DELETE FROM catalogue_uses WHERE record_id = ?", (record_id,))
    for uses_id in uses:
        known = connection.execute(
            "INSERT INTO catalogue_uses SELECT ?, record_id FROM catalogue WHERE record_id = ?",
            (record_id, uses_id),
        )
        if known.rowcount == 0:
            return False
    return True


def used(connection: sqlite3.Connection, record_id: str) -> bool:
    """Whether another record needs this one."""
    row = connection.execute(
        "SELECT 1 FROM catalogue_uses WHERE uses_id = ? LIMIT 1", (record_id,)
    ).fetchone()
    return row is not None


def remove(connection: sqlite3.Connection, record_id: str) -> None:
    connection.execute("DELETE FROM catalogue WHERE record_id = ?", (record_id,))
