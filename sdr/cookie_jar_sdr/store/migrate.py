"""Bring a database to the version of this program, with a backup before.

Each file in ``migrations/`` raises the version by one and is applied as a whole
or not at all. A database of a newer version is never opened: going back means
the older program together with the backup that the newer one made.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from importlib import resources  # nosemgrep - Python 3.12 and later only
from typing import Final

#: Marks a file as ours: "CJSR", and "CJSH" for the history.
APPLICATION_ID: Final = 0x434A5352
HISTORY_ID: Final = 0x434A5348
_FILE: Final = re.compile(r"(\d{4})_[a-z_]+\.sql")


class MigrationError(Exception):
    """The database cannot be used by this program."""


def _load(name: str) -> tuple[str, ...]:
    folder = resources.files(__package__) / name
    names = sorted(entry.name for entry in folder.iterdir() if _FILE.fullmatch(entry.name))
    if [int(name[:4]) for name in names] != list(range(1, len(names) + 1)):
        raise MigrationError("the migrations are not numbered without a gap")
    return tuple((folder / name).read_text(encoding="utf-8") for name in names)


MIGRATIONS: Final = _load("migrations")
HISTORY_MIGRATIONS: Final = _load("history_migrations")
SCHEMA_VERSION: Final = len(MIGRATIONS)


def statements(script: str) -> Iterator[str]:
    """The single statements of a script.

    ``executescript`` would commit before it starts, and so take away the
    transaction that makes a migration whole.
    """
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            yield pending
            pending = ""
    if re.sub(r"--[^\n]*", "", pending).strip():
        raise MigrationError("a migration ends within a statement")


def version_of(connection: sqlite3.Connection, ours: int = APPLICATION_ID) -> int:
    """The version of an open database; 0 if it is empty. Refuses a foreign one."""
    (application,) = connection.execute("PRAGMA application_id").fetchone()
    (version,) = connection.execute("PRAGMA user_version").fetchone()
    (tables,) = connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    if application == 0 and version == 0 and tables == 0:
        return 0
    if application != ours or version < 1:
        raise MigrationError("the file is not a database of this platform, or not this one")
    return int(version)


def migrate(
    connection: sqlite3.Connection,
    present: int,
    migrations: tuple[str, ...] = MIGRATIONS,
    ours: int = APPLICATION_ID,
) -> None:
    """Apply what is missing. An interruption leaves the last whole version."""
    if present > len(migrations):
        raise MigrationError(
            f"the database has version {present}, and this program knows {len(migrations)}. "
            "Use the newer program, or restore the backup made before the update"
        )
    for number, script in enumerate(migrations[present:], start=present + 1):
        # A table that is built anew is dropped for a moment. That must not delete
        # what points to it. The check below finds whatever is broken in the end.
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("BEGIN IMMEDIATE")
        try:
            for statement in statements(script):
                connection.execute(statement)
            broken = connection.execute("PRAGMA foreign_key_check").fetchone()
            if broken is not None:
                raise MigrationError(f"migration {number} leaves a broken reference")
            connection.execute(f"PRAGMA application_id = {ours}")  # nosemgrep - a number
            connection.execute(f"PRAGMA user_version = {number}")  # nosemgrep - a number
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        finally:
            connection.execute("PRAGMA foreign_keys = ON")
