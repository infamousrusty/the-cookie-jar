"""Settings in the database. A setting that was never changed is not stored."""

from __future__ import annotations

import json
import sqlite3

import msgspec

from ..contracts import from_mapping
from ..interface.accounts import PlatformSettings


def read(connection: sqlite3.Connection) -> PlatformSettings:
    """All settings. One that a newer program stored is not read."""
    stored = {
        row["name"]: json.loads(row["value"])
        for row in connection.execute("SELECT name, value FROM settings")
    }
    return from_mapping(PlatformSettings, stored)


def write(connection: sqlite3.Connection, settings: PlatformSettings) -> None:
    connection.executemany(
        "INSERT INTO settings VALUES (?, ?) "
        "ON CONFLICT (name) DO UPDATE SET value = excluded.value",
        [(name, json.dumps(value)) for name, value in msgspec.to_builtins(settings).items()],
    )
