"""Every database index is there for a question, and every list is read and not sorted.

What is compared is the plan that SQLite makes for the statements which the receiver really
asks. How an index of an earlier release gets there is in ``test_released_data.py``.
"""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3

import pytest

from wardrive_receiver import notes
from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.detection import store
from wardrive_receiver.map_layers import Area
from wardrive_receiver.schema import (
    DB_SCHEMA_VERSION,
    INDEXES,
    OLDEST_VERSION,
    TABLES,
    OldIndexError,
    prepare,
)

UPLOAD = "a" * 32
AREA = Area(54, -32, 55, -31)
ADDRESS = "02:00:00:00:00:01"


@pytest.fixture
def database(tmp_path) -> WardriveDatabase:
    database = WardriveDatabase(tmp_path / "wardrive.sqlite3")
    database.initialize_sync()
    rows = [{"Type": "WIFI", "MAC": ADDRESS, "SSID": "Net", "RSSI": -60}]
    about = {"submission_id": UPLOAD, "format": "json"}
    database.ingest_upload_sync(json.dumps(rows).encode(), about, "incoming/one")
    return database


def _plans(database: WardriveDatabase, monkeypatch, ask) -> list[tuple[str, str]]:
    """The statements that a question is made of, each with how SQLite answers it."""
    asked: list[str] = []
    read = database._read
    with read() as db, monkeypatch.context() as patch:
        db.set_trace_callback(asked.append)
        patch.setattr(database, "_read", lambda: contextlib.nullcontext(db))
        ask(database)
        db.set_trace_callback(None)
        return [
            (sql, "\n".join(row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}")))
            for sql in asked
            if sql.startswith(("SELECT", "WITH"))
        ]


def _export(**filters):
    def ask(database: WardriveDatabase) -> None:
        list(database.export_observations_sync(limit=10, **filters))

    return ask


def _list(**filters):
    return lambda database: database.list_observations_sync(**filters)


def _devices(**filters):
    return lambda database: database.device_profiles_sync(**filters)


# For each database index the questions that it is there for.
def _said_by(database):
    with database._read() as db:
        store.said_by(db, UPLOAD)


QUESTIONS = {
    "idx_finding_last": [lambda database: database.findings_sync(status="all")],
    "idx_finding_status_last": [lambda database: database.findings_sync(status="trusted")],
    "idx_finding_said_upload": [_said_by],
    "idx_upload_date": [lambda database: database.list_uploads_sync()],
    "idx_obs_timestamp": [
        _list(),
        _list(page=101),
        _list(min_rssi=-60, max_rssi=-40),
        _list(review_status="reviewed"),
        _list(since="2026-10-01", until="2026-10-02"),
        _list(query="net"),
        _list(has_gps=True),
        _export(),
        _export(with_place=True, honour_opt_out=True),
        _export(with_place=True, for_wigle=True),
    ],
    "idx_obs_type_time": [
        _list(radio_type="WIFI"),
        _list(radio_type="WIFI", since="2026-10-01"),
        _list(radio_type="WIFI", min_rssi=-60, review_status="reviewed", has_gps=True),
    ],
    "idx_obs_category_time": [
        _list(detection_category="WIFI_ACCESS_POINT"),
        _list(detection_category="WIFI_ACCESS_POINT", radio_type="WIFI", until="2026-10-02"),
    ],
    "idx_obs_upload_time": [
        _list(upload_id=UPLOAD),
        _list(upload_id=UPLOAD, radio_type="WIFI", query="net", since="2026-10-01"),
        _export(upload_id=UPLOAD),
    ],
    "idx_obs_geo": [_list(has_gps=True)],
    "idx_obs_ssid": [_export(honour_opt_out=True)],
    "idx_obs_key": [lambda database: database.device_profile_sync(ADDRESS, "WIFI")],
    "idx_heard_device": [lambda database: database.device_profile_sync(ADDRESS, "WIFI")],
    "idx_dev_last": [
        _devices(),
        _devices(page=7),
        _devices(query="net"),
        _devices(since="2026-10-01"),
        _devices(detection_category="FLOCK"),
    ],
    "idx_dev_tech_last": [_devices(technology="WIFI"), _devices(technology="BLE", query="x")],
    "idx_dev_category_last": [_devices(group="cameras")],
    "idx_dev_vendor": [_devices(maker="Example"), lambda database: database.stats_sync()],
    "idx_obs_map_area": [lambda database: database.map_view_sync(AREA, 9, limit=5)],
    "idx_obs_map_drive": [lambda database: database.map_tracks_sync(AREA, limit=5)],
    "idx_obs_key_opted_out": [lambda database: database.map_summary_sync()],
    "idx_obs_annotated": [lambda database: database.annotated_sync()],
}

# Those that a page of a list is read from.
LISTS = (
    "idx_upload_date",
    "idx_obs_timestamp",
    "idx_obs_type_time",
    "idx_obs_category_time",
    "idx_obs_upload_time",
    "idx_dev_last",
    "idx_dev_tech_last",
)


@pytest.mark.parametrize("name", INDEXES)
def test_every_database_index_answers_a_question(database, monkeypatch, name):
    """Each costs time with every upload and room on the disk. (KeyError: what is it for?)"""
    for ask in QUESTIONS[name]:
        plans = _plans(database, monkeypatch, ask)
        assert any(re.search(rf"\b{name}\b", plan) for _, plan in plans), plans


@pytest.mark.parametrize("name", LISTS)
def test_no_page_of_a_list_is_sorted_first(database, monkeypatch, name):
    """The newest come first, whatever is asked for: nobody waits for all to be sorted."""
    for ask in QUESTIONS[name]:
        plans = _plans(database, monkeypatch, ask)
        pages = [plan for sql, plan in plans if re.search(r"ORDER BY .* LIMIT", sql, re.DOTALL)]
        assert pages and not any("TEMP B-TREE" in plan for plan in pages), plans


def test_an_index_that_was_changed_or_taken_away_is_there_again_after_a_start(database):
    with database._connect() as db:
        db.execute("DROP INDEX idx_obs_geo")
        db.execute("DROP INDEX idx_obs_ssid")
        db.execute("CREATE INDEX idx_obs_ssid ON observations(ssid,mac)")
        db.execute("CREATE INDEX idx_of_somebody ON observations(note)")
    database.initialize_sync()
    with database._read() as db:
        made = dict(
            db.execute("SELECT name,sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")
        )
    assert made == {name: f"CREATE INDEX {name} ON {on}" for name, on in INDEXES.items()}


def test_a_file_with_somebody_elses_tables_is_not_written_over(tmp_path):
    """An empty one is left from a first start that was cut off. This one says something."""
    with contextlib.closing(sqlite3.connect(tmp_path / "wardrive.sqlite3")) as db:
        db.execute("CREATE TABLE uploads(name TEXT)")
        db.execute("INSERT INTO uploads VALUES('somebody')")
        db.commit()
        with pytest.raises(OldIndexError, match="which version"), db:
            prepare(db, 0)
        assert db.execute("SELECT name FROM uploads").fetchall() == [("somebody",)]
        with pytest.raises(OldIndexError, match="older than"), db:
            prepare(db, OLDEST_VERSION - 1)


def test_a_new_index_has_the_tables_and_no_others(database):
    with database._read() as db:
        there = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        assert sorted(there) == sorted(TABLES)
        assert db.execute("SELECT value FROM meta").fetchall()[0][0] == str(DB_SCHEMA_VERSION)
    assert notes.ANNOTATED_SQL in INDEXES["idx_obs_annotated"]
