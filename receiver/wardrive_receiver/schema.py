"""The tables and database indexes of the receiver's index, and how an older one gets them.

Everything the index consists of stands here once: :data:`TABLES` as this release makes
them, :data:`INDEXES` as this release wants them, and :data:`_STEPS`, what an index of an
earlier release needs until its tables are the same. :func:`prepare` does all of that in one
transaction, so an index that was cut off on the way is as it was before, version and all,
and the next start does it again.

A step adds or drops something. It never reads the observations again to work out what a
newer release would have made of them. For that there is the archive: such a change asks for
the index to be made anew (``service/rebuild.py``). It looks whether a part of it is done
already, because an earlier release can have left one. A step that has been released is never
changed, only followed by another one. Before one is added, ``scripts/released_data.py`` has
the last release write a data folder, with which the tests then start (ADR-0043).
"""

from __future__ import annotations

import sqlite3
import string
from collections.abc import Callable

from . import devices
from .detection import tables as findings
from .map_layers import MAPPABLE_SQL, OPTED_IN_SQL
from .notes import ANNOTATED_SQL, say_all_filed

DB_SCHEMA_VERSION = 10

# The version of the first release. No index that people have is older.
OLDEST_VERSION = 8

# The form in which an address identifies a device: surrounding ASCII white
# space and the separators removed, letters lowered. Up to 1.0.0-alpha.10 an
# address was stored with the separators that its file had. It is written once
# because SQLite uses an index on an expression only for a query that repeats
# the expression. The stored address and the candidate are both put through it
# by SQLite, so the two sides of the comparison cannot disagree about what
# "lowered" means.
KEY_SQL = (
    "replace(replace(replace(lower(trim({}, ' ' || char(9,10,11,12,13))),':',''),'-',''),'.','')"
)
DEVICE_KEY_SQL = KEY_SQL.format("mac")

# A network that asks not to be mapped, by its name (``map_layers.py``).
IS_OPTED_OUT_SQL = f"NOT ({OPTED_IN_SQL})"

_LOOKUP_SETS = """(
    id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT NOT NULL UNIQUE,
    first_used_at TEXT NOT NULL, summary_json TEXT NOT NULL DEFAULT '{}'
)"""

TABLES = {
    "meta": "(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "uploads": """(
        upload_id TEXT PRIMARY KEY, received_at TEXT NOT NULL, format TEXT NOT NULL,
        content_type TEXT NOT NULL, sha256 TEXT NOT NULL,
        integrity_status TEXT NOT NULL DEFAULT 'verified', payload_bytes INTEGER NOT NULL,
        record_count INTEGER NOT NULL DEFAULT 0, archive_relative_path TEXT NOT NULL,
        indexed_at TEXT NOT NULL, source_metadata_json TEXT NOT NULL DEFAULT '{}',
        source_id TEXT, source_name TEXT
    )""",
    # The columns stand in the order in which the releases added them.
    "observations": """(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        upload_id TEXT NOT NULL REFERENCES uploads(upload_id) ON DELETE CASCADE,
        source_row INTEGER NOT NULL, timestamp TEXT, radio_type TEXT NOT NULL DEFAULT 'UNKNOWN',
        detection_category TEXT NOT NULL DEFAULT 'UNCLASSIFIED', mac TEXT, ssid TEXT,
        auth_mode TEXT, channel INTEGER, frequency INTEGER, rssi REAL, latitude REAL,
        longitude REAL, altitude REAL, accuracy REAL, rcois TEXT, manufacturer_id TEXT,
        service_uuids TEXT, manufacturer_data TEXT, service_data TEXT, address_type TEXT,
        source_collection TEXT, node_mac TEXT, serial TEXT, method TEXT, signature_code TEXT,
        signature_profile TEXT, sf_flags INTEGER, spam_hint INTEGER, record_type TEXT,
        raw_json TEXT NOT NULL, technology TEXT NOT NULL DEFAULT 'UNKNOWN',
        classification_confidence REAL NOT NULL DEFAULT 0,
        classification_rule_id TEXT NOT NULL DEFAULT 'builtin.no-match',
        classification_evidence TEXT NOT NULL DEFAULT '[]', vendor_name TEXT, vendor_prefix TEXT,
        vendor_registry TEXT, address_flags TEXT NOT NULL DEFAULT '{}', bluetooth_company_id TEXT,
        bluetooth_company_name TEXT, service_uuid_names TEXT NOT NULL DEFAULT '[]', mcc TEXT,
        mnc TEXT, lac TEXT, tac TEXT, cell_id TEXT, enodeb_id TEXT, nci TEXT, pci INTEGER,
        band TEXT, network_generation TEXT, rsrp REAL, rsrq REAL, sinr REAL,
        review_status TEXT NOT NULL DEFAULT 'new', note TEXT NOT NULL DEFAULT '',
        map_excluded INTEGER NOT NULL DEFAULT 0, advertising_data TEXT,
        lookup_set_id INTEGER,
        UNIQUE(upload_id, source_row)
    )""",
    "audit_log": """(
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, action TEXT NOT NULL,
        target_type TEXT NOT NULL, target_id TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}'
    )""",
    # Which lookup data labelled a row. ``lookup_set_id`` is NULL for a row that was
    # labelled before this was recorded; it is never guessed.
    "lookup_sets": _LOOKUP_SETS,
    # One record for each device (``devices.py``).
    **devices.TABLES,
    # What the detection modules made of it (``detection/store.py``).
    **findings.TABLES,
}

# Each is written with every observation and takes up its share of the disk, so each is here
# for a question that is asked (``tests/test_schema.py`` asks them all).
INDEXES = {
    "idx_upload_date": "uploads(received_at)",
    # A page of the list, newest first, for each of its common filters.
    "idx_obs_timestamp": "observations(timestamp)",
    "idx_obs_type_time": "observations(radio_type,timestamp)",
    "idx_obs_category_time": "observations(detection_category,timestamp)",
    "idx_obs_upload_time": "observations(upload_id,timestamp)",
    # How many observations there are, and how many of them have a position.
    "idx_obs_geo": "observations(latitude, longitude)",
    # How many observations a file that is meant to be handed on may name.
    "idx_obs_ssid": "observations(ssid)",
    # An index whose expression changes gets another name: an older release that is
    # installed again makes its own by name, and could not use this one.
    # What was observed of one device. Not a partial index: SQLite then
    # needs "mac IS NOT NULL" in the query to use it.
    "idx_obs_key": f"observations({DEVICE_KEY_SQL}, technology)",
    # The map: what it may show, in the order each question is asked,
    # with the columns its common filters need, so that counting a
    # city or following a drive never reads the wide rows themselves.
    "idx_obs_map_area": (
        "observations(latitude,longitude,radio_type,timestamp,detection_category,rssi,"
        f"review_status) WHERE {MAPPABLE_SQL}"
    ),
    "idx_obs_map_drive": (
        f"observations(upload_id,timestamp,latitude,longitude,radio_type) WHERE {MAPPABLE_SQL}"
    ),
    "idx_obs_key_opted_out": f"observations({DEVICE_KEY_SQL}) WHERE {IS_OPTED_OUT_SQL}",
    # What people wrote on the observations of an upload.
    "idx_obs_annotated": f"observations(upload_id) WHERE {ANNOTATED_SQL}",
    **devices.INDEXES,
    **findings.INDEXES,
}


class OldIndexError(RuntimeError):
    """The index is from before the first release, or is none of the receiver's.

    Nothing knows how to bring it up to date, and nothing has to: like a damaged one it is
    made anew from the archive.
    """


def _record_lookup_sets(db: sqlite3.Connection) -> None:
    """The releases that did this first did it a statement at a time.

    So an index that one of them was cut off in has a part of it. So has one that was opened
    by a release of version 8 again: that one says 8, and leaves the rest.
    """
    db.execute(f"CREATE TABLE IF NOT EXISTS lookup_sets {_LOOKUP_SETS}")  # nosemgrep - a constant
    there = {row[1] for row in db.execute("PRAGMA table_info(observations)")}
    if "lookup_set_id" not in there:
        db.execute("ALTER TABLE observations ADD COLUMN lookup_set_id INTEGER")


def _have_notes_filed_and_devices(db: sqlite3.Connection) -> None:
    """An index with a lower version has things written on observations that are in no file.

    Also one that had this version before: an earlier release opens it, makes its own
    version of it, and writes into the index alone. Then the records of the devices, which
    the earlier releases put together when somebody asks for them, are not right any more.

    What goes is a table of how far the index of a time before the releases was read again.
    """
    db.execute("DROP TABLE IF EXISTS migration_state")
    say_all_filed(db, False)
    for name, columns in (devices.TABLES | findings.TABLES).items():
        db.execute(f"CREATE TABLE IF NOT EXISTS {name} {columns}")  # nosemgrep - constants
    devices.make_anew(db, device_key)


def device_key(mac: str) -> str:
    """The address as it identifies a device, for use outside a query.

    Mirrors ``DEVICE_KEY_SQL`` as SQLite is normally built: the separators are gone and only
    ASCII is folded. An address is hexadecimal; anything else in the field is matched as it
    was received.
    """
    return mac.strip(_ASCII_WHITE_SPACE).translate(_ASCII_LOWER)


_ASCII_WHITE_SPACE = " \t\n\x0b\x0c\r"
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase, ":-.")


# What brings an index to a version, from the one before it.
_STEPS: dict[int, Callable[[sqlite3.Connection], None]] = {
    9: _record_lookup_sets,
    10: _have_notes_filed_and_devices,
}


def prepare(db: sqlite3.Connection, found: int) -> None:
    """Make a new index, or bring one with the version ``found`` up to date.

    ``found`` is 0 where no version is named. To be called outside a transaction, on a
    connection that commits at the end if nothing was raised.
    """
    db.execute("BEGIN IMMEDIATE")
    if not found:
        _make_tables(db)
    elif found < OLDEST_VERSION:
        raise OldIndexError(f"the index has version {found}, older than {OLDEST_VERSION}")
    else:
        for version in range(found + 1, DB_SCHEMA_VERSION + 1):
            _STEPS[version](db)
    _index(db)
    if found != DB_SCHEMA_VERSION:
        db.execute(
            "INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)",
            (str(DB_SCHEMA_VERSION),),
        )


def _make_tables(db: sqlite3.Connection) -> None:
    """Make them all, in place of what a first start left that an earlier release did not finish."""
    there = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    for (name,) in db.execute(there).fetchall():
        quoted = '"' + name.replace('"', '""') + '"'
        if db.execute(f"SELECT 1 FROM {quoted} LIMIT 1").fetchone():  # nosec B608 - quoted above  # nosemgrep
            raise OldIndexError("the index does not say which version it has")
        db.execute(f"DROP TABLE {quoted}")  # nosemgrep - quoted above
    for name, columns in TABLES.items():
        db.execute(f"CREATE TABLE {name} {columns}")  # nosemgrep - constants


def _index(db: sqlite3.Connection) -> None:
    """Make the database indexes that are missing, and drop what no question needs.

    One whose definition has changed is made again. That can happen without a new version:
    the rule for which networks the map leaves out is part of some of them.
    """
    wanted = {name: f"CREATE INDEX {name} ON {on}" for name, on in INDEXES.items()}
    there = dict(
        db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        ).fetchall()
    )
    for name in there:
        if wanted.get(name) != there[name]:
            db.execute(f'DROP INDEX "{name}"')  # nosemgrep - a name out of this file
    for name, statement in wanted.items():
        if there.get(name) != statement:
            db.execute(statement)
