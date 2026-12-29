"""What holds for every table of the history: nothing stays for ever."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import NamedTuple

from ..contracts import IdKind, first_id


class Table(NamedTuple):
    """A table whose id sorts by the time at which something was found."""

    name: str
    key: str
    ids: IdKind
    #: More rows are not kept, however young they are.
    most: int


def trim(connection: sqlite3.Connection, table: Table) -> int:
    """Remove the oldest ones of which there are too many."""
    return connection.execute(
        f"DELETE FROM {table.name} WHERE {table.key} <= "  # nosec B608 - names of our own
        f"(SELECT {table.key} FROM {table.name} ORDER BY {table.key} DESC LIMIT 1 OFFSET ?)",
        (table.most,),
    ).rowcount


def forget(
    connection: sqlite3.Connection, table: Table, before_us: int, devices: Iterable[str]
) -> int:
    """Remove what was found before this time, what is too much, and what was heard by a
    radio that nobody knows any more.

    When it was found is in the id, and this machine has made it. When it began is what
    the clock of another machine says.
    """
    count = connection.execute(  # nosemgrep
        f"DELETE FROM {table.name} WHERE {table.key} < ?",  # nosec B608 - names of our own
        (first_id(table.ids, before_us // 1000),),
    ).rowcount
    count += trim(connection, table)
    known = set(devices)
    there = connection.execute(f"SELECT DISTINCT device_id FROM {table.name}").fetchall()  # nosec B608  # nosemgrep
    for (device_id,) in there:
        if device_id not in known:
            count += connection.execute(  # nosemgrep
                f"DELETE FROM {table.name} WHERE device_id = ?",  # nosec B608
                (device_id,),
            ).rowcount
    return count
