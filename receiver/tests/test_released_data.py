"""This release starts with the data of every earlier one, wherever it is cut off.

The data folders in ``fixtures/released`` were written by those releases themselves
(``scripts/released_data.py``). There is one for each release whose index is not the same as
that of the release before it.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from service_helpers import make_config, run

from wardrive_receiver import notes
from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.notes import ANNOTATED_SQL
from wardrive_receiver.schema import DB_SCHEMA_VERSION, OLDEST_VERSION
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service.errors import INDEX_DAMAGED
from wardrive_receiver.service.receiver import Receiver

RELEASED = {path.stem: path for path in Path(__file__).parent.glob("fixtures/released/*.json")}
OLDEST, NEWEST = "1.0.0-alpha.4", "1.0.0-alpha.9"
# What the script wrote on them: by address, for those whose upload was not deleted.
WRITTEN = {
    "02:00:00:00:00:02": ("interesting", "Seen again: a café", 0),
    "02:00:00:00:00:03": ("new", "", 1),
    "02:00:00:00:00:04": ("reviewed", "Asks to be left out", 0),
}
# What a release does to an index of version 8, a statement at a time.
_SETS = """CREATE TABLE lookup_sets(
    id INTEGER PRIMARY KEY AUTOINCREMENT, sha256 TEXT NOT NULL UNIQUE,
    first_used_at TEXT NOT NULL, summary_json TEXT NOT NULL DEFAULT '{}'
)"""
_LABEL = "ALTER TABLE observations ADD COLUMN lookup_set_id INTEGER"
DELETED_LATER = {"02:00:00:00:01:01": ("ignored", "Goes with its upload", 0)}


@pytest.fixture(autouse=True)
def _whenever_the_tests_run(monkeypatch):
    """The data are of one day: neither the uploads nor the audit trail are due."""
    monkeypatch.setattr(receiver_module, "AUDIT_DAYS", 36_500)


def _config(folder: Path):
    config = make_config(folder)
    return replace(config, storage=replace(config.storage, retention_days=36_500))


def _index(config) -> Path:
    return config.storage.data_dir / "wardrive.sqlite3"


def _unpack(tmp_path: Path, release: str):
    """The data folder of a release, and the settings to start with it."""
    config = _config(tmp_path)
    said = json.loads(RELEASED[release].read_text(encoding="utf-8"))
    config.storage.data_dir.mkdir(mode=0o700)
    for name, text in said["archive"].items():
        path = config.storage.data_dir / "archive" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    with closing(sqlite3.connect(_index(config))) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("\n".join(said["index"]))
    return config


async def _start_and_stop(config) -> Receiver:
    receiver = Receiver(config)
    await receiver.start()
    try:
        assert receiver.refusal is None
        await receiver._looking
    finally:
        await receiver.stop()
    return receiver


def _all(index: Path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(index)) as db:
        return db.execute(query).fetchall()


def _of_people(index: Path) -> dict[str, tuple]:
    query = f"SELECT mac,review_status,note,map_excluded FROM observations WHERE {ANNOTATED_SQL}"
    return {mac: tuple(said) for mac, *said in _all(index, query)}


def _made_of(index: Path) -> dict[str, object]:
    """Its tables, by their columns, and its database indexes, by their definition."""
    with closing(sqlite3.connect(index)) as db:
        tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        definitions = dict(
            db.execute("SELECT name,sql FROM sqlite_master WHERE type='index'").fetchall()
        )
        columns = {name: db.execute(f"PRAGMA table_xinfo({name})").fetchall() for name in tables}
    return {"tables": columns, "indexes": definitions}


def _observations(index: Path) -> list[dict]:
    with closing(sqlite3.connect(index)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM observations ORDER BY id")]


def _notes_in(config) -> dict[str, tuple]:
    archive = config.storage.data_dir / "archive"
    return {
        item.mac: (item.review_status, item.note, int(item.map_excluded))
        for path in archive.rglob(notes.FILE)
        for item in notes.read(path.parent)
    }


def _version(index: Path) -> int:
    return int(_all(index, "SELECT value FROM meta WHERE key='schema_version'")[0][0])


def test_there_is_data_of_every_version():
    said = {
        release: re.search(r"'schema_version','(\d+)'", path.read_text(encoding="utf-8"))[1]
        for release, path in RELEASED.items()
    }
    # Before a version is added in schema.py: scripts/released_data.py <last release>
    earlier = set(range(OLDEST_VERSION, DB_SCHEMA_VERSION))
    assert {int(version) for version in said.values()} == earlier
    assert (said[OLDEST], said[NEWEST]) == ("8", "9")


@pytest.mark.parametrize("release", RELEASED)
def test_a_start_brings_everything_along(tmp_path, release):
    config = _unpack(tmp_path, release)
    index = _index(config)
    before, audit = _observations(index), _all(index, "SELECT * FROM audit_log ORDER BY id")
    written = _of_people(index)
    assert written == (WRITTEN if len(before) < 8 else WRITTEN | DELETED_LATER)

    run(_start_and_stop(config))

    fresh = tmp_path / "fresh.sqlite3"
    WardriveDatabase(fresh).initialize_sync()
    assert _version(index) == DB_SCHEMA_VERSION
    assert _made_of(index) == _made_of(fresh)
    assert _all(index, "PRAGMA integrity_check") == [("ok",)]
    # Nothing is said of a row that nobody knows, and all else is as it was.
    assert _observations(index) == [{"lookup_set_id": None, **row} for row in before]
    # What people wrote lies beside the uploads now.
    assert _notes_in(config) == written
    # The trail is the same, but does not say any more what was searched for.
    after = _all(index, "SELECT * FROM audit_log ORDER BY id")
    exports = [row for row in audit if row[2] == "evidence_exported"]
    assert [row for row in after if row[2] != "evidence_exported"] == [
        row for row in audit if row not in exports
    ]
    for old, new in zip(exports, (row for row in after if row not in audit), strict=True):
        details = json.loads(new[5])
        assert re.fullmatch(r"query_hmac=[0-9a-f]{32}", details.pop("filters"))
        assert (*old[:5], {**details, "filters": "query=02%3A00%3A00%3A00%3A00%3A01"}) == (
            *new[:5],
            json.loads(old[5]) | {"filters": "query=02%3A00%3A00%3A00%3A00%3A01"},
        )
    assert not any("02:00" in str(row) or "02%3A" in str(row) for row in after)

    # A second start finds nothing to do.
    run(_start_and_stop(config))
    assert _all(index, "SELECT * FROM audit_log ORDER BY id") == after


@pytest.mark.parametrize("release", RELEASED)
def test_what_people_wrote_is_in_an_index_that_is_made_from_nothing(tmp_path, release):
    """Only the archive is left, as after a backup is restored without the index."""
    config = _unpack(tmp_path, release)
    run(_start_and_stop(config))
    written = _of_people(_index(config))
    assert written and len(written) == len(_notes_in(config))

    for path in config.storage.data_dir.glob("wardrive.sqlite3*"):
        path.unlink()
    run(_start_and_stop(config))
    assert _of_people(_index(config)) == written
    assert _notes_in(config) == written


@pytest.mark.parametrize(
    "before",
    [
        pytest.param([_SETS], id="cut off after the table"),
        pytest.param([_SETS, _LABEL], id="cut off after the column"),
        pytest.param(
            [_SETS, _LABEL, "DROP TABLE migration_state"], id="opened again after this release"
        ),
    ],
)
def test_what_an_earlier_release_has_done_of_a_step_is_not_in_the_way(tmp_path, before):
    """Those from alpha.5 to alpha.9 did it a statement at a time, with the version at the end.

    And alpha.4 writes its version into whatever index it opens.
    """
    (tmp_path / "cut").mkdir()
    config = _unpack(tmp_path / "cut", OLDEST)
    with closing(sqlite3.connect(_index(config))) as db:
        for statement in before:
            db.execute(statement)
        db.commit()
    assert _version(_index(config)) == 8
    run(_start_and_stop(config))
    (tmp_path / "whole").mkdir()
    whole = _unpack(tmp_path / "whole", OLDEST)
    run(_start_and_stop(whole))
    assert _made_of(_index(config)) == _made_of(_index(whole))
    assert _observations(_index(config)) == _observations(_index(whole))
    assert _notes_in(config) == _notes_in(whole) != {}


# Brings an index up to date once for each statement of it, and is killed there.
CUT_OFF = """
import os, shutil, signal, sqlite3, sys
from pathlib import Path
from wardrive_receiver.database import WardriveDatabase

source, folder = Path(sys.argv[1]), Path(sys.argv[2])
connect, seen, last = sqlite3.connect, 0, 0

def traced(*args, **kwargs):
    db = connect(*args, **kwargs)
    db.execute("PRAGMA cache_size=1")  # so that half of it is on the disk already

    def ask(statement):
        global seen
        if statement == "BEGIN IMMEDIATE" or seen:
            seen += 1
        if seen == last:
            os.kill(os.getpid(), signal.SIGKILL)

    db.set_trace_callback(ask)
    return db

while True:
    last += 1
    copy = folder / str(last)
    copy.mkdir()
    shutil.copy(source, copy / source.name)
    child = os.fork()
    if not child:
        sqlite3.connect = traced
        WardriveDatabase(copy / source.name).initialize_sync()
        os._exit(0)
    status = os.waitpid(child, 0)[1]
    if not status:
        break
    if os.waitstatus_to_exitcode(status) != -signal.SIGKILL:
        sys.exit("it failed instead of being killed")
print(last)
"""


@pytest.mark.parametrize("release", [OLDEST, NEWEST])
def test_a_start_that_is_killed_leaves_the_old_index_or_the_new_one(tmp_path, release):
    """At every statement of the way, and the next start does all of it."""
    config = _unpack(tmp_path, release)
    index, copies = _index(config), tmp_path / "copies"
    with closing(sqlite3.connect(index)) as db:
        db.execute("PRAGMA journal_mode=DELETE")
    found, before = _version(index), _observations(index)
    copies.mkdir()
    ran = subprocess.run(
        [sys.executable, "-c", CUT_OFF, str(index), str(copies)],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert ran.returncode == 0, ran.stderr
    times = int(ran.stdout)
    whole = _made_of(copies / str(times) / index.name)
    assert times > 15

    cut_off = 0
    for number in range(1, times):
        copy = copies / str(number) / index.name
        cut_off += any(path.stat().st_size for path in copy.parent.glob("*-*"))
        database = WardriveDatabase(copy)
        version = database._stored_version_sync()
        assert version in {found, DB_SCHEMA_VERSION}
        database.initialize_sync()
        assert _version(copy) == DB_SCHEMA_VERSION
        assert _made_of(copy) == whole
        assert _all(copy, "PRAGMA integrity_check") == [("ok",)]
        assert _observations(copy) == [{"lookup_set_id": None, **row} for row in before]
    assert cut_off > times / 2


def test_a_disk_that_is_full_on_the_way_leaves_the_index_as_it_was(tmp_path, monkeypatch):
    config = _unpack(tmp_path, OLDEST)
    index = _index(config)
    connect = sqlite3.connect

    def full(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.execute(f"PRAGMA max_page_count={db.execute('PRAGMA page_count').fetchone()[0]}")
        return db

    before = _made_of(index)
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", full)
        with pytest.raises(sqlite3.OperationalError, match="full"):
            WardriveDatabase(index).initialize_sync()
    assert (_version(index), _made_of(index)) == (8, before)
    run(_start_and_stop(config))
    assert _version(index) == DB_SCHEMA_VERSION


def test_an_index_from_before_the_first_release_is_made_anew(tmp_path):
    """Nobody knows how to bring it up to date, and the archive has all of it."""
    config = _unpack(tmp_path, OLDEST)
    index = _index(config)
    with closing(sqlite3.connect(index)) as db:
        db.execute("UPDATE meta SET value='7' WHERE key='schema_version'")
        db.commit()

    async def body():
        receiver = Receiver(config)
        await receiver.start()
        try:
            assert receiver.refusal == INDEX_DAMAGED
            await receiver.rebuild()
            async with asyncio.timeout(20):
                while (state := await receiver.about_rebuild())["state"] == "running":
                    await asyncio.sleep(0.01)
            assert (state["state"], state["uploads"]) == ("done", 3)
            assert receiver.refusal is None
        finally:
            await receiver.stop()

    run(body())
    assert _of_people(index) == WRITTEN | DELETED_LATER
    assert _version(index) == DB_SCHEMA_VERSION
