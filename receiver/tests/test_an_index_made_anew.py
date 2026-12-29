"""A damaged index does not stop the receiver, and can be made anew from the archive."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from service_helpers import CSV_UPLOAD, INGEST_PATH, bearer, make_config, run

from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.service import rebuild as rebuild_module
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service import room
from wardrive_receiver.service.admin import build_admin_app
from wardrive_receiver.service.data_api import ACTOR_HEADER
from wardrive_receiver.service.errors import (
    INDEX_BEING_REBUILT,
    INDEX_DAMAGED,
    NOT_ENOUGH_DISK_SPACE,
)
from wardrive_receiver.service.ingest import build_ingest_app
from wardrive_receiver.service.receiver import Receiver

REBUILD = {"method": "POST", "path": "/v1/data/rebuild", "json": {"confirm": "rebuild"}}
DAMAGED = (503, {"error": INDEX_DAMAGED.code})
BUILDING = (503, {"error": INDEX_BEING_REBUILT.code})
ACTOR = "a" * 32


def _drive(names: int, first: int = 0) -> bytes:
    rows = [
        f"02:00:00:00:{n >> 8:02x}:{n & 255:02x},Example {n},WIFI,51.5,-0.{n:04d}"
        for n in range(first, first + names)
    ]
    return "\n".join(["MAC,SSID,Type,CurrentLatitude,CurrentLongitude", *rows]).encode()


async def _with(config, body):
    receiver = Receiver(config)
    await receiver.start()
    clients = [
        TestClient(TestServer(app))
        for app in (build_ingest_app(receiver, config.ingest), build_admin_app(receiver))
    ]
    for client in clients:
        await client.start_server()
    try:
        return await body(*clients, receiver)
    finally:
        for client in clients:
            await client.close()
        await receiver.stop()


async def _ask(client, method, path, **kwargs):
    async with client.request(method, path, **kwargs) as response:
        return response.status, await response.json()


async def _upload(client, token, key="one", payload=CSV_UPLOAD):
    headers = {**bearer(token), "Content-Type": "text/csv", "Idempotency-Key": key}
    return await _ask(client, "POST", INGEST_PATH, data=payload, headers=headers)


async def _until(condition) -> None:
    async with asyncio.timeout(20):
        while not condition():
            await asyncio.sleep(0.01)


def _index(config) -> Path:
    return config.storage.data_dir / "wardrive.sqlite3"


def _rows(path: Path, query: str) -> list[tuple]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(query).fetchall()


WHAT_PEOPLE_DID = (
    "SELECT upload_id,source_row,mac,review_status,note,map_excluded FROM observations "
    "WHERE review_status<>'new' OR note<>'' OR map_excluded ORDER BY 1,2"
)
WHAT_WAS_SEEN = (
    "SELECT upload_id,source_row,mac,ssid,latitude,longitude,raw_json "
    "FROM observations ORDER BY 1,2"
)


def _stored(config, uploads: int = 4, names: int = 200) -> str:
    """An index with uploads that somebody has worked on. Returns the node's token."""

    async def body(ingest, admin, receiver):
        _, token = await receiver.add_source("Node North")
        for number in range(uploads):
            assert (await _upload(ingest, token, str(number), _drive(names, number)))[0] == 200
        for number, change in enumerate(
            (
                {"note": "a note", "review_status": "new", "map_excluded": False},
                {"note": "", "review_status": "ignored", "map_excluded": False},
                {"note": "", "review_status": "new", "map_excluded": True},
            )
        ):
            path = f"/v1/data/observations/{1 + number * names}"
            headers = {ACTOR_HEADER: ACTOR}
            assert (await _ask(admin, "PATCH", path, json=change, headers=headers))[0] == 200
        return token

    return run(_with(config, body))


def _only_in_the_index(config) -> None:
    """As an earlier release left it: what people did is in no file beside the uploads."""
    files = list(config.storage.data_dir.glob("archive/incoming/*/*/annotations.json"))
    assert files
    for path in files:
        path.unlink()
    with closing(sqlite3.connect(_index(config))) as db:
        db.execute("DELETE FROM meta WHERE key='annotations_filed'")
        db.execute("DROP INDEX idx_obs_annotated")
        db.commit()


def _damage(path: Path, table: str, *, silently: bool = False) -> None:
    """Overwrite one page that holds rows of a table, from the middle of it.

    Or let it say that it holds fewer than it does: nobody who reads it notices that.
    """
    with closing(sqlite3.connect(path)) as db:
        (size,) = db.execute("PRAGMA page_size").fetchone()
        (root,) = db.execute("SELECT rootpage FROM sqlite_master WHERE name=?", (table,)).fetchone()
    data = bytearray(path.read_bytes())
    page = root
    while data[(page - 1) * size] == 5:  # an inner page: go to the child in its middle
        start = (page - 1) * size
        cells = int.from_bytes(data[start + 3 : start + 5], "big")
        pointer = start + 12 + 2 * (cells // 2)
        cell = start + int.from_bytes(data[pointer : pointer + 2], "big")
        page = int.from_bytes(data[cell : cell + 4], "big")
    start = (page - 1) * size
    if silently:
        assert int.from_bytes(data[start + 3 : start + 5], "big") > 2
        data[start + 3 : start + 5] = (2).to_bytes(2, "big")
    else:
        data[start : start + size] = b"\xa5" * size
    path.write_bytes(data)


def _spoil(path: Path, text: str) -> None:
    """Make a letter of a text one that there is not, wherever it stands in the file."""
    data = path.read_bytes()
    assert text.encode() in data
    path.write_bytes(data.replace(text.encode(), b"\xff" + text.encode()[1:]))


def _redefine(path: Path, made: str, said: str) -> None:
    """A search index that was made as one thing and says that it is another."""
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"CREATE INDEX probe {made}")
        db.execute("PRAGMA writable_schema=ON")
        db.execute(
            "UPDATE sqlite_master SET sql=? WHERE name='probe'", (f"CREATE INDEX probe {said}",)
        )
        db.commit()


def _destroy_a_search_index(path: Path) -> None:
    """One that no question uses, so that nobody but a check of the file meets it."""
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE INDEX probe ON observations(note) WHERE id<0")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        [(page,)] = db.execute("SELECT rootpage FROM sqlite_master WHERE name='probe'")
        [(size,)] = db.execute("PRAGMA page_size")
    with path.open("r+b") as file:
        file.seek((page - 1) * size)
        file.write(b"\xff" * size)


# -- a damaged index -----------------------------------------------------------------


def _cut(path: Path) -> None:
    os.truncate(path, path.stat().st_size // 2)


def _garble(path: Path) -> None:
    path.write_bytes(b"\x00not an index\x00" * 1000)


@pytest.mark.parametrize("harm", [_cut, _garble, lambda path: _damage(path, "observations")])
def test_a_receiver_with_a_damaged_index_starts_and_says_so(tmp_path, harm, caplog):
    config = make_config(tmp_path)
    token = _stored(config)
    harm(_index(config))
    harmed = _index(config).read_bytes()

    async def body(ingest, admin, receiver):
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        assert await _upload(ingest, token, "new") == DAMAGED
        assert await _ask(admin, "GET", "/v1/data/uploads") == DAMAGED
        assert await _ask(admin, "POST", "/v1/sources", json={"name": "two"}) == DAMAGED
        assert await _ask(admin, "POST", "/v1/data/reindex") == DAMAGED
        status = (await _ask(admin, "GET", "/v1/status"))[1]
        assert (status["index_damaged"], status["uploads"], status["sources"]) == (1, None, 1)
        assert status["archive_bytes"] > 0
        document = (await _ask(admin, "GET", "/v1/diagnostics"))[1]
        assert document["process"]["refusing_uploads"] == INDEX_DAMAGED.code
        assert "index" in document["unavailable"] and document["audited"] is False

    run(_with(config, body))
    assert _index(config).read_bytes() == harmed, "nothing is repaired without being asked"
    assert "the index is damaged" in caplog.text


@pytest.mark.parametrize(
    "text",
    ["incoming/20", "verified", "{day}T", "{sha256}", "CREATE TABLE uploads", "TABLE uploads"],
    ids=["path", "state", "time", "digest", "schema", "schema, quoted"],
)
def test_one_broken_letter_does_not_stop_the_receiver(tmp_path, text):
    """SQLite does not look at letters, so it finds the index sound."""
    config = make_config(tmp_path)
    token = _stored(config)
    seen = _rows(_index(config), WHAT_WAS_SEEN)
    sha256 = hashlib.sha256(_drive(200)).hexdigest()
    _spoil(_index(config), text.format(day=datetime.now(UTC).date(), sha256=sha256))

    async def body(ingest, admin, receiver):
        await _until(lambda: receiver.refusal or receiver._looking.done())
        if receiver.refusal is None:
            assert (await _ask(admin, "GET", "/v1/data/uploads"))[1]["total"] == 4
            assert (await _upload(ingest, token, "new"))[0] == 200
            # Its files are found and deleted, whatever is said of them.
            for upload_id in {row[0] for row in seen}:
                assert await receiver.delete_upload(upload_id)
            assert len(receiver._archive.entries_sync()) == 1
        else:
            assert receiver.refusal == INDEX_DAMAGED
            result = await _rebuilt(admin, receiver)
            assert (result["state"], result["uploads"]) == ("done", 4)
            assert (await _upload(ingest, token, "new"))[0] == 200

    run(_with(config, body))


def test_a_disk_that_fails_for_a_moment(tmp_path, monkeypatch, caplog):
    """The index cannot be read, which says nothing of what is in it. So it is tried again."""
    monkeypatch.setattr(receiver_module, "ROOM_PAUSE", 0.05)
    config = make_config(tmp_path)
    token = _stored(config)
    opens, is_failing = WardriveDatabase.initialize_sync, True

    def fails(self):
        if not is_failing:
            return opens(self)
        err = sqlite3.OperationalError("disk I/O error")
        err.sqlite_errorcode = sqlite3.SQLITE_IOERR
        raise err

    monkeypatch.setattr(WardriveDatabase, "initialize_sync", fails)

    async def body(ingest, admin, receiver):
        nonlocal is_failing
        assert await _upload(ingest, token, "new") == DAMAGED
        await asyncio.sleep(0.2)
        assert caplog.text.count("the index is damaged") == 1  # And not every minute.
        # It can also be made anew. The attempts to open the old one do not come between.
        assert (await _rebuilt(admin, receiver)) == {"state": "failed", "error": "rebuild_failed"}
        assert receiver.refusal == INDEX_DAMAGED
        is_failing = False
        await _until(lambda: receiver.refusal is None)
        assert (await _upload(ingest, token, "new"))[0] == 200
        assert receiver.database.stats_sync()["uploads"] == 5

    run(_with(config, body))


def test_the_old_index_is_not_opened_while_a_new_one_is_being_made(tmp_path, monkeypatch):
    """An upload stored in the old one meanwhile would be gone with it."""
    monkeypatch.setattr(receiver_module, "ROOM_PAUSE", 0.05)
    config = make_config(tmp_path)
    _stored(config)
    opens, is_failing = WardriveDatabase.initialize_sync, True
    is_opening, go_on = threading.Event(), threading.Event()

    def slow(self):
        if is_failing:
            err = sqlite3.OperationalError("disk I/O error")
            err.sqlite_errorcode = sqlite3.SQLITE_IOERR
            raise err
        if self.path == _index(config) and not go_on.is_set():
            is_opening.set()
            go_on.wait(10)
        opens(self)

    monkeypatch.setattr(WardriveDatabase, "initialize_sync", slow)

    async def body(_ingest, _admin, receiver):
        nonlocal is_failing
        is_failing = False
        await _until(is_opening.is_set)
        asked = asyncio.create_task(receiver.rebuild())
        await asyncio.sleep(0.1)
        assert not asked.done()
        go_on.set()
        assert (await asked)["state"] == "running" and receiver.refusal == INDEX_BEING_REBUILT
        await _until(lambda: receiver.rebuilt["state"] != "running")
        assert receiver.rebuilt["state"] == "done"

    run(_with(config, body))


def test_an_index_that_is_being_made_anew_is_not_opened_beside_it(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver_module, "ROOM_PAUSE", 0.02)
    monkeypatch.setattr(receiver_module, "REBUILD_SECONDS", 0)
    config = make_config(tmp_path)
    _stored(config)
    opens, adds = WardriveDatabase.initialize_sync, WardriveDatabase.index_entry_sync
    is_failing, is_finishing = True, threading.Event()

    def fails(self):
        if is_failing:
            err = sqlite3.OperationalError("disk I/O error")
            err.sqlite_errorcode = sqlite3.SQLITE_IOERR
            raise err
        opens(self)

    def slow(self, *given):
        time.sleep(0.1)
        return adds(self, *given)

    finishes = rebuild_module.Rebuild.finish_sync
    monkeypatch.setattr(WardriveDatabase, "initialize_sync", fails)
    monkeypatch.setattr(WardriveDatabase, "index_entry_sync", slow)
    monkeypatch.setattr(
        rebuild_module.Rebuild,
        "finish_sync",
        lambda self: (is_finishing.set(), finishes(self)),
    )

    async def body(_ingest, _admin, receiver):
        nonlocal is_failing
        await receiver.rebuild()
        is_failing = False
        while not is_finishing.is_set():
            assert receiver.refusal == INDEX_BEING_REBUILT
            await asyncio.sleep(0.01)
        await _until(lambda: receiver.rebuilt["state"] == "done")

    run(_with(config, body))


AN_EXPORT = {"path": "/v1/data/export", "json": {"format": "json", "profile": "share_safe"}}
A_NOTE = {
    "path": "/v1/data/observations/1",
    "json": {"note": "new", "review_status": "new", "map_excluded": False},
}


@pytest.mark.parametrize(
    ("table", "method", "asked"),
    [("observations", "POST", AN_EXPORT), ("audit_log", "PATCH", A_NOTE)],
    ids=["reading", "writing"],
)
def test_damage_that_shows_later_is_noticed(tmp_path, table, method, asked):
    config = make_config(tmp_path)
    token = _stored(config)

    async def body(ingest, admin, receiver):
        await receiver._looking
        assert receiver.refusal is None
        _damage(_index(config), table)
        async with admin.request(method, **asked) as response:
            assert response.status == 500
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        assert await _upload(ingest, token, "new") == DAMAGED

    run(_with(config, body))


def test_a_definition_that_is_no_text_any_more_is_damage(tmp_path):
    """SQLite quotes it in its error, which Python then cannot read."""
    config = make_config(tmp_path)
    _stored(config)

    async def body(_ingest, admin, receiver):
        await receiver._looking
        _spoil(_index(config), "TABLE uploads")
        assert (await _ask(admin, "GET", "/v1/data/uploads"))[0] == 500
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        assert (await _rebuilt(admin, receiver))["uploads"] == 4

    run(_with(config, body))


def test_how_an_index_is_looked_over(tmp_path):
    config = make_config(tmp_path)
    _stored(config, uploads=3, names=2000)
    database = WardriveDatabase(_index(config))
    assert database.look_over_sync() == "ok"
    assert database.look_over_sync(stop=lambda: True) == "", "it can be ended"
    # A search index with other values than its table, which only the full look compares.
    _redefine(_index(config), "ON observations(note)", "ON observations(ssid)")
    assert database.look_over_sync() == "ok"
    assert "probe" in database.look_over_sync(full=True)


def test_what_an_index_takes_of_the_disk(tmp_path):
    config = make_config(tmp_path)
    _stored(config, uploads=3, names=2000)
    database = WardriveDatabase(_index(config))
    file = _index(config).stat().st_size
    assert database.size_sync() == file
    with closing(sqlite3.connect(_index(config))) as other:
        other.execute("UPDATE observations SET serial='x'")
        other.commit()
        log = _index(config).with_name("wardrive.sqlite3-wal").stat().st_size
        assert log > 0 and database.size_sync() == file + log
        # What a deletion leaves empty is used again, although the file stays as it is.
        other.execute("DELETE FROM observations")
        other.commit()
        other.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert database.size_sync() < _index(config).stat().st_size / 2


def test_a_check_that_finds_something_has_all_of_it_looked_over(tmp_path):
    config = make_config(tmp_path)
    _stored(config)

    async def body(_ingest, admin, receiver):
        await receiver._looking
        _destroy_a_search_index(_index(config))
        health = (await _ask(admin, "GET", "/v1/data/health"))[1]
        assert health["integrity"]["ok"] is False
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)

    run(_with(config, body))


@pytest.mark.parametrize("is_there", [False, True], ids=["another index", "one that is given up"])
def test_a_look_that_ends_late_says_nothing_of_another_index(
    tmp_path, monkeypatch, caplog, is_there
):
    config = make_config(tmp_path)
    _stored(config)
    looks, go_on = WardriveDatabase.look_over_sync, threading.Event()
    seen = []

    def slowly(self, *args):
        seen.append(self)
        if self is not seen[0]:
            return looks(self, *args)
        assert go_on.wait(10)
        return "damaged"

    monkeypatch.setattr(WardriveDatabase, "look_over_sync", slowly)

    async def body(_ingest, admin, receiver):
        looking = receiver._looking
        if is_there:
            async with receiver._hold.change():  # The rebuild waits until this is over.
                await receiver.rebuild()
                go_on.set()
                await _until(looking.done)
                assert receiver.refusal == INDEX_BEING_REBUILT
        else:
            assert (await _rebuilt(admin, receiver))["state"] == "done"
        go_on.set()
        await looking
        await _until(lambda: receiver.refusal is None)

    run(_with(config, body))
    assert "the index is damaged" not in caplog.text


def test_a_look_that_the_stop_cuts_off_says_nothing(tmp_path, monkeypatch, caplog):
    config = make_config(tmp_path)
    _stored(config)
    began = threading.Event()

    def waits(_self, _full, stop):
        began.set()
        until = time.monotonic() + 10
        while not stop() and time.monotonic() < until:
            time.sleep(0.01)
        return ""

    async def body(_ingest, _admin, _receiver):
        await asyncio.to_thread(began.wait, 10)

    with monkeypatch.context() as patch:
        patch.setattr(WardriveDatabase, "look_over_sync", waits)
        start = time.monotonic()
        run(_with(config, body))
        assert time.monotonic() - start < 5
    assert "damaged" not in caplog.text


def test_retention_goes_on_without_an_index(tmp_path):
    config = make_config(tmp_path)
    _stored(config)
    root = config.storage.data_dir / "archive" / "incoming"
    entries = sorted(root.glob("*/*"))
    # One by what it says of itself, one by its day only, and two that are not due.
    (root / "2020-01-01").mkdir()
    by_day = entries[0].rename(root / "2020-01-01" / entries[0].name)
    (by_day / "metadata.json").write_text("{}")
    metadata = entries[1] / "metadata.json"
    metadata.write_text(
        json.dumps({**json.loads(metadata.read_text()), "received_at": "2020-01-01T00:00:00+00:00"})
    )
    old = entries[2].rename(root / "2020-01-01" / entries[2].name)  # moved by hand
    _garble(_index(config))

    async def body(_ingest, admin, receiver):
        run_ = (await _ask(admin, "POST", "/v1/retention/run"))[1]
        # The rows are still in the damaged file.
        assert (run_["uploads_purged"], run_["complete"]) == (2, False)
        assert sorted(root.glob("*/*")) == sorted([old, entries[3]])
        assert receiver.archive_bytes == receiver._archive.size_bytes_sync()

    run(_with(config, body))


# -- made anew ----------------------------------------------------------------------------


async def _progress(admin, receiver) -> dict:
    """What is said of the rebuild, less what is the same or the time of day each time."""
    status, said = await _ask(admin, "GET", "/v1/data/rebuild")
    assert status == 200
    assert said.pop("needed_bytes") == (
        receiver.config.storage.min_free_bytes + room.INDEX_FACTOR * receiver.archive_bytes
    )
    assert said.pop("free_bytes") > 0
    if said["state"] in ("done", "failed"):
        finished_at = datetime.fromisoformat(said.pop("finished_at"))
        assert abs((datetime.now(UTC) - finished_at).total_seconds()) < 60
    return said


async def _rebuilt(admin, receiver) -> dict:
    assert (await _ask(admin, **REBUILD, headers={ACTOR_HEADER: ACTOR}))[0] == 202
    await asyncio.wait_for(receiver._rebuilding, 30)
    return await _progress(admin, receiver)


def test_a_sound_index_is_the_same_again(tmp_path):
    config = make_config(tmp_path)
    token = _stored(config)
    seen, done = (_rows(_index(config), query) for query in (WHAT_WAS_SEEN, WHAT_PEOPLE_DID))
    audit = (
        "SELECT created_at,action,details_json,upload_id,source_row FROM audit_log "
        "LEFT JOIN observations ON observations.id=target_id AND target_type='observation' "
        "ORDER BY audit_log.id"
    )
    audited = _rows(_index(config), audit)
    assert len(done) == 3 and len(audited) == 4

    async def body(ingest, admin, receiver):
        result = await _rebuilt(admin, receiver)
        assert result == {
            "state": "done",
            "uploads": 4,
            "failed": 0,
            "unreadable": 0,
            "annotations": 3,
            "audit_rows": 4,
            "not_taken_over": 0,
            "observations_unread": 0,
            "parts_unread": 0,
            "uploads_lost": 0,
        }
        assert receiver.refusal is None
        assert (await _upload(ingest, token, "0", _drive(200)))[1]["status"] == "duplicate"
        assert (await _upload(ingest, token, "new"))[0] == 200
        status = (await _ask(admin, "GET", "/v1/status"))[1]
        # The old index is in the quarantine, and is no upload.
        assert (status["uploads"], status["quarantined"]) == (5, 0)
        assert status["quarantine_bytes"] > status["archive_bytes"]
        await receiver.delete_upload(
            next(iter(receiver.database.upload_ids_sync() - {row[0] for row in seen}))
        )

    run(_with(config, body))
    assert _rows(_index(config), WHAT_WAS_SEEN) == seen
    assert _rows(_index(config), WHAT_PEOPLE_DID) == done
    now = _rows(_index(config), audit)
    assert now[:4] == audited
    assert now[4][1] == "index_rebuilt" and json.loads(now[4][2])["actor"] == ACTOR
    assert _index(config).stat().st_mode & 0o777 == 0o600
    left = {path.name for path in config.storage.data_dir.glob("wardrive.sqlite3*")}
    assert left == {"wardrive.sqlite3"}


def test_what_can_be_read_of_a_damaged_index_is_taken_over(tmp_path):
    """One page of 1,600 rows is gone, and with it what is in there and nothing else."""
    config = make_config(tmp_path)
    _stored(config, names=400)
    with sqlite3.connect(_index(config)) as db:
        db.execute("UPDATE observations SET note='row '||id")
    db.close()
    _only_in_the_index(config)
    seen = _rows(_index(config), WHAT_WAS_SEEN)
    _damage(_index(config), "observations")

    async def body(_ingest, admin, receiver):
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        result = await _rebuilt(admin, receiver)
        assert (result["uploads"], result["audit_rows"], result["not_taken_over"]) == (4, 4, 0)
        assert 1 <= result["observations_unread"] <= 40 and result["parts_unread"] == 0
        assert result["annotations"] == 1600 - result["observations_unread"]
        assert (await _ask(admin, "GET", "/v1/data/health"))[1]["integrity"]["ok"] is True

    run(_with(config, body))
    assert _rows(_index(config), WHAT_WAS_SEEN) == seen
    (kept,) = config.storage.data_dir.glob("archive/quarantine/*/quarantine.json")
    assert json.loads(kept.read_text())["reason"] == "index_replaced"
    assert (kept.parent / "entry").read_bytes().startswith(b"SQLite format 3")


def _write_on_all(config) -> None:
    """Something on each of the 1,600, in the index and in no file."""
    _stored(config, names=400)
    with closing(sqlite3.connect(_index(config))) as db:
        db.execute("UPDATE observations SET note='row '||id")
        db.commit()
    _only_in_the_index(config)


def _all_filed(config) -> bool:
    said = _rows(_index(config), "SELECT value FROM meta WHERE key='annotations_filed'")
    return said == [("1",)]


def _annotations(config) -> list[Path]:
    return sorted(config.storage.data_dir.glob("archive/incoming/*/*/annotations.json"))


def test_what_is_beside_the_uploads_is_not_in_doubt(tmp_path):
    """Nobody is told to look for something that is there."""
    config = make_config(tmp_path)
    _write_on_all(config)

    async def look(_ingest, _admin, receiver):
        await receiver._looking

    run(_with(config, look))
    assert _all_filed(config) and len(_annotations(config)) == 4
    with closing(sqlite3.connect(_index(config))) as db:
        # Nobody wrote that: no entry of the audit log says so.
        db.execute("UPDATE observations SET note='of the damage' WHERE id=1")
        db.commit()
    _damage(_index(config), "observations")

    async def body(_ingest, admin, receiver):
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        result = await _rebuilt(admin, receiver)
        assert (result["annotations"], result["not_taken_over"]) == (1600, 0)
        assert (result["observations_unread"], result["parts_unread"]) == (0, 0)

    run(_with(config, body))
    notes = {row[4] for row in _rows(_index(config), WHAT_PEOPLE_DID)}
    assert notes == {f"row {number}" for number in range(1, 1601)}
    assert _all_filed(config)


async def _in_doubt(admin, receiver) -> None:
    result = await _rebuilt(admin, receiver)
    lost = 1600 - result["annotations"]
    assert (0 < lost <= 40) and result["observations_unread"] == lost
    assert (result["not_taken_over"], result["parts_unread"]) == (0, 0)


@pytest.mark.parametrize("silently", [True, False])
def test_what_was_in_no_file_when_the_index_was_damaged_is_in_doubt(tmp_path, silently):
    """The first start writes the files from an index before that was looked over."""
    config = make_config(tmp_path)
    _write_on_all(config)
    _damage(_index(config), "observations", silently=silently)

    async def body(_ingest, admin, receiver):
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        await _in_doubt(admin, receiver)

    run(_with(config, body))


@pytest.mark.parametrize("is_started_again", [True, False])
def test_what_was_in_a_file_that_cannot_be_read_is_in_doubt(tmp_path, is_started_again):
    config = make_config(tmp_path)
    _write_on_all(config)

    async def body(_ingest, admin, receiver):
        await receiver._looking
        assert _all_filed(config)
        for path in _annotations(config):
            path.write_text("{")
        _damage(_index(config), "observations")
        if not is_started_again:
            await _in_doubt(admin, receiver)

    run(_with(config, body))

    async def again(_ingest, admin, receiver):
        await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        await _in_doubt(admin, receiver)

    if is_started_again:
        run(_with(config, again))


def test_a_note_in_a_file_that_fits_nothing_is_counted(tmp_path):
    config = make_config(tmp_path)
    _stored(config)
    first = _annotations(config)[0]
    first.write_text(first.read_text().replace('"02:', '"06:'))

    async def body(_ingest, admin, receiver):
        result = await _rebuilt(admin, receiver)
        # And what the index says of the observation that it was written on is there.
        assert (result["annotations"], result["not_taken_over"]) == (3, 1)

    run(_with(config, body))


def test_rows_that_can_be_read_and_make_no_sense(tmp_path):
    config = make_config(tmp_path)
    _stored(config)

    async def body(_ingest, admin, receiver):
        await receiver._looking
        with sqlite3.connect(_index(config)) as db:
            db.execute("PRAGMA writable_schema=ON")
            db.execute("UPDATE sqlite_master SET sql=replace(sql,'NOT NULL','') WHERE type='table'")
        db.close()
        with sqlite3.connect(_index(config)) as db:
            db.execute("UPDATE audit_log SET created_at=NULL WHERE id=1")
            db.execute("UPDATE observations SET note=CAST(x'ff41' AS TEXT) WHERE note<>''")
            db.execute("UPDATE observations SET note=NULL WHERE review_status='ignored'")
        db.close()
        _only_in_the_index(config)
        result = await _rebuilt(admin, receiver)
        assert (result["annotations"], result["audit_rows"]) == (3, 3)
        assert (result["not_taken_over"], result["parts_unread"]) == (1, 0)

    run(_with(config, body))
    notes = sorted(row[4] for row in _rows(_index(config), WHAT_PEOPLE_DID))
    assert notes == ["", "", "\ufffdA"]


def test_a_note_is_not_put_on_somebody_else(tmp_path):
    """What an earlier release read in a line may not be what is read there now."""
    config = make_config(tmp_path)
    _stored(config)

    async def body(_ingest, admin, receiver):
        await receiver._looking
        with sqlite3.connect(_index(config)) as db:
            db.execute("UPDATE observations SET mac='02:00:00:00:99:99' WHERE note<>''")
            db.execute("UPDATE observations SET review_status='unheard of' WHERE map_excluded")
        db.close()
        _only_in_the_index(config)
        result = await _rebuilt(admin, receiver)
        assert (result["annotations"], result["not_taken_over"]) == (1, 2)

    run(_with(config, body))
    ((*_, state, note, is_off_map),) = _rows(_index(config), WHAT_PEOPLE_DID)
    assert (state, note, is_off_map) == ("ignored", "", 0)


@pytest.mark.parametrize(
    ("harm", "unread"),
    [
        # Nobody knows what was in it, so nothing is said to be all there.
        (_garble, (0, 800, 2)),
        (Path.unlink, (0, 0, 1)),
        # Its four rows are gone, and that they were four is still known.
        (lambda path: _damage(path, "audit_log"), (4, 0, 0)),
        (lambda path: _damage(path, "uploads"), (0, 0, 1)),
    ],
    ids=["no index", "no file", "audit_log", "uploads"],
)
def test_the_uploads_are_there_again_whatever_is_left_of_the_index(tmp_path, harm, unread):
    config = make_config(tmp_path)
    _stored(config)
    seen = _rows(_index(config), WHAT_WAS_SEEN)

    async def body(_ingest, admin, receiver):
        await receiver._looking
        harm(_index(config))
        result = await _rebuilt(admin, receiver)
        assert (result["state"], result["uploads"]) == ("done", 4)
        counts = ("not_taken_over", "observations_unread", "parts_unread")
        assert tuple(result.get(name, 0) for name in counts) == unread

    run(_with(config, body))
    assert _rows(_index(config), WHAT_WAS_SEEN) == seen


def test_an_upload_without_its_file_is_counted_as_lost(tmp_path):
    config = make_config(tmp_path)
    _stored(config)
    # Two are gone, and somebody had worked on both. The time of one is up.
    gone, expired, _ = (row[0] for row in _rows(_index(config), WHAT_PEOPLE_DID))
    with sqlite3.connect(_index(config)) as db:
        db.execute("UPDATE uploads SET received_at='2020-01-01' WHERE upload_id=?", (expired,))
    db.close()
    for upload_id in (gone, expired):
        (entry,) = config.storage.data_dir.glob(f"archive/incoming/*/{upload_id}")
        shutil.rmtree(entry)

    async def body(_ingest, admin, receiver):
        result = await _rebuilt(admin, receiver)
        assert (result["uploads"], result["uploads_lost"]) == (2, 1)
        # What was written about them is not counted a second time.
        assert (result["annotations"], result["not_taken_over"]) == (1, 0)
        assert receiver.database.stats_sync()["integrity_warnings"] == 0

    run(_with(config, body))


def test_what_is_due_is_not_indexed_again(tmp_path):
    config = make_config(tmp_path)
    _stored(config)

    async def body(_ingest, admin, receiver):
        due, *others = sorted(receiver._archive.entries_sync())
        metadata = json.loads((due / "metadata.json").read_text())
        metadata["received_at"] = "2020-01-01T00:00:00+00:00"
        (due / "metadata.json").write_text(json.dumps(metadata))
        # Two people press the button at once, and it is done once.
        asked = [_ask(admin, **REBUILD) for _ in range(2)]
        assert sorted(status for status, _ in await asyncio.gather(*asked)) == [202, 503]
        await asyncio.wait_for(receiver._rebuilding, 30)
        assert receiver.rebuilt["uploads"] == 3
        assert sorted(receiver._archive.entries_sync()) == others

    run(_with(config, body))


def test_uploads_that_cannot_be_indexed_are_set_aside(tmp_path):
    config = make_config(tmp_path)
    _stored(config)

    async def body(_ingest, admin, receiver):
        # While it runs: a start would set them aside before they are met.
        unreadable, unheard_of, *_ = sorted(receiver._archive.entries_sync())
        (unreadable / "metadata.json").write_text("{")
        payload = b'{"nobody": "here"'
        next(unheard_of.glob("payload.*")).write_bytes(payload)
        metadata = json.loads((unheard_of / "metadata.json").read_text())
        metadata |= {
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "payload_bytes": len(payload),
            "format": "json",
        }
        (unheard_of / "metadata.json").write_text(json.dumps(metadata))
        result = await _rebuilt(admin, receiver)
        # The first is no upload at all, the second is one that has nothing to index.
        assert (result["uploads"], result["failed"], result["uploads_lost"]) == (2, 1, 2)
        reasons = [
            json.loads(note.read_text())["reason"]
            for note in config.storage.data_dir.glob("archive/quarantine/*/quarantine.json")
        ]
        assert len(reasons) == 3 and "index_failed" in reasons

    run(_with(config, body))


def test_an_upload_that_cannot_be_read_does_not_cost_the_others(tmp_path, monkeypatch, caplog):
    config = make_config(tmp_path)
    _stored(config)
    indexes = WardriveDatabase._index_archived

    async def body(_ingest, admin, receiver):
        bad, *_ = sorted(receiver._archive.entries_sync())

        def reads(self, path, *args):
            if path.parent == bad:
                raise OSError(5, "Input/output error")
            return indexes(self, path, *args)

        with monkeypatch.context() as patch:
            patch.setattr(WardriveDatabase, "_index_archived", reads)
            result = await _rebuilt(admin, receiver)
        counts = ("uploads", "failed", "unreadable", "uploads_lost")
        assert [result[name] for name in counts] == [3, 0, 1, 1]
        # It stays where it is, and is there again when it can be read.
        assert bad.is_dir() and receiver.refusal is None
        assert (await _ask(admin, "POST", "/v1/data/reindex"))[1]["indexed"] == 1
        return bad.name

    assert f"/{run(_with(config, body))} error=Input/output error" in caplog.text


@pytest.mark.parametrize("is_moved", [False, True], ids=["to open it", "to give it its name"])
def test_a_disk_that_is_full_at_the_very_end_is_waited_for(tmp_path, monkeypatch, is_moved):
    monkeypatch.setattr(receiver_module, "ROOM_PAUSE", 0.05)
    config = make_config(tmp_path)
    token = _stored(config)
    replaces, opens = rebuild_module._replace_sync, WardriveDatabase.initialize_sync
    is_full = False

    def full():
        raise OSError(28, "No space left on device")

    def replace(index, archive):
        nonlocal is_full
        if is_moved and index.exists():
            is_full = True
            archive.set_index_aside_sync(index)
        if is_moved and is_full:
            full()
        replaces(index, archive)
        is_full = not is_moved

    monkeypatch.setattr(rebuild_module, "_replace_sync", replace)
    monkeypatch.setattr(
        WardriveDatabase, "initialize_sync", lambda self: full() if is_full else opens(self)
    )

    async def body(ingest, admin, receiver):
        nonlocal is_full
        assert (await _rebuilt(admin, receiver))["state"] == ("failed" if is_moved else "done")
        assert receiver.refusal == NOT_ENOUGH_DISK_SPACE
        is_full = False
        await _until(lambda: receiver.refusal is None)
        assert (await _upload(ingest, token, "new"))[0] == 200
        assert receiver.database.stats_sync()["uploads"] == 5

    run(_with(config, body))


def test_uploads_are_refused_and_progress_is_told_meanwhile(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver_module, "REBUILD_SECONDS", 0)  # one upload for each step
    config = make_config(tmp_path)
    token = _stored(config)
    indexes = WardriveDatabase.index_entry_sync
    began, go_on = threading.Semaphore(0), threading.Semaphore(0)

    def slowly(self, *args):
        began.release()
        assert go_on.acquire(timeout=10)
        return indexes(self, *args)

    monkeypatch.setattr(WardriveDatabase, "index_entry_sync", slowly)

    async def body(ingest, admin, receiver):
        assert await _progress(admin, receiver) == {"state": "none"}
        for unconfirmed in ({}, {"confirm": "yes"}):
            assert await _ask(admin, "POST", "/v1/data/rebuild", json=unconfirmed) == (
                400,
                {"error": "confirmation_required"},
            )
        assert (await _ask(admin, **REBUILD))[1] == {"state": "running", "uploads": 0, "done": 0}
        await asyncio.to_thread(began.acquire, timeout=10)
        assert await _ask(admin, **REBUILD) == BUILDING
        assert await _upload(ingest, token, "new") == BUILDING
        assert await _ask(admin, "GET", "/v1/data/uploads") == BUILDING
        assert (await _ask(admin, "GET", "/v1/status"))[1]["index_being_rebuilt"] == 1
        go_on.release()
        await asyncio.to_thread(began.acquire, timeout=10)
        progress = {"state": "running", "uploads": 4, "done": 1}
        assert await _progress(admin, receiver) == progress

        # A backup comes between two uploads, and copies the old index, which is whole.
        backup = asyncio.create_task(receiver.begin_backup())
        await asyncio.sleep(0.05)
        go_on.release(3)
        assert await backup is True
        await asyncio.sleep(0.1)
        assert receiver.rebuilt["state"] == "running"
        assert _rows(_index(config), "PRAGMA integrity_check") == [("ok",)]
        receiver.end_backup()
        await asyncio.wait_for(receiver._rebuilding, 20)
        assert receiver.rebuilt["state"] == "done"
        assert (await _upload(ingest, token, "new"))[0] == 200

    run(_with(config, body))


def test_a_change_that_has_begun_is_made_before_the_index_is_replaced(tmp_path, monkeypatch):
    """The number of an observation is another one in the new index."""
    config = make_config(tmp_path)
    _stored(config)
    changes = WardriveDatabase.update_observation_sync
    begun, go_on = threading.Event(), threading.Event()

    def slowly(self, *args, **kwargs):
        begun.set()
        assert go_on.wait(10)
        return changes(self, *args, **kwargs)

    monkeypatch.setattr(WardriveDatabase, "update_observation_sync", slowly)

    async def body(_ingest, admin, receiver):
        with receiver.database._read() as db:
            which = db.execute("SELECT upload_id,source_row FROM observations WHERE id=300")
            which = tuple(which.fetchone())
        change = {"note": "in time", "review_status": "new", "map_excluded": False}
        late = asyncio.create_task(_ask(admin, "PATCH", "/v1/data/observations/300", json=change))
        await asyncio.to_thread(begun.wait, 10)
        rebuilt = asyncio.create_task(_rebuilt(admin, receiver))
        await asyncio.sleep(0.3)
        assert receiver.rebuilt == {"state": "running", "uploads": 0, "done": 0}
        go_on.set()
        assert (await late)[0] == 200
        assert (await rebuilt)["annotations"] == 4
        return which

    which = run(_with(config, body))
    noted = "SELECT upload_id,source_row FROM observations WHERE note='in time'"
    assert _rows(_index(config), noted) == [which]


@pytest.mark.parametrize("why", [INDEX_BEING_REBUILT, INDEX_DAMAGED])
def test_a_node_is_added_with_all_that_belongs_to_it_or_not_at_all(tmp_path, monkeypatch, why):
    """Its token is shown once. Without the answer, a node would be there that nobody can use."""
    config = make_config(tmp_path)
    _stored(config)
    writes = receiver_module.write_json_atomic
    begun, go_on = threading.Event(), threading.Event()
    looked = threading.Event()

    def slowly(*args):
        begun.set()
        assert go_on.wait(10)
        return writes(*args)

    def look(_self, _full, _stop):
        assert looked.wait(10)
        return "a page is wrong" if why == INDEX_DAMAGED else ""

    monkeypatch.setattr(receiver_module, "write_json_atomic", slowly)
    monkeypatch.setattr(WardriveDatabase, "look_over_sync", look)

    async def body(ingest, admin, receiver):
        adding = asyncio.create_task(_ask(admin, "POST", "/v1/sources", json={"name": "two"}))
        await asyncio.to_thread(begun.wait, 10)
        if why == INDEX_DAMAGED:
            looked.set()
        else:
            monkeypatch.setattr(WardriveDatabase, "look_over_sync", lambda _self, *_args: "ok")
            assert (await _ask(admin, **REBUILD))[0] == 202
        await _until(lambda: receiver.refusal == why)
        # Nothing new begins now.
        assert await _ask(admin, "POST", "/v1/sources", json={"name": "three"}) == (
            why.status,
            {"error": why.code},
        )
        go_on.set()
        status, added = await adding
        assert status == 201 and receiver.authenticate(added["token"]) is not None
        looked.set()
        if why == INDEX_DAMAGED:
            await receiver._looking
            monkeypatch.setattr(WardriveDatabase, "look_over_sync", lambda _self, *_args: "ok")
            assert (await _rebuilt(admin, receiver))["state"] == "done"
        await receiver._rebuilding
        audited = (await _ask(admin, "GET", "/v1/data/audit"))[1]["items"]
        assert sum(entry["action"] == "source_added" for entry in audited) == 2

    run(_with(config, body))


def test_an_upload_that_is_being_deleted_is_gone_before_the_index_is_replaced(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(receiver_module, "DELETE_SECONDS", 0)  # one block for each step
    config = make_config(tmp_path)
    _stored(config, names=1000)
    deletes, asked = WardriveDatabase.delete_rows_sync, threading.Event()

    def delete(self, *args, **more):
        assert asked.wait(10)
        return deletes(self, *args, **more)

    monkeypatch.setattr(WardriveDatabase, "delete_rows_sync", delete)

    async def body(_ingest, admin, receiver):
        upload_id = next(iter(receiver.database.upload_ids_sync()))
        path = f"/v1/data/uploads/{upload_id}"
        deletion = asyncio.create_task(_ask(admin, "DELETE", path, json={"confirm": upload_id}))
        await asyncio.sleep(0.05)
        rebuilt = asyncio.create_task(_rebuilt(admin, receiver))
        await _until(lambda: receiver.refusal == INDEX_BEING_REBUILT)
        asked.set()
        assert (await deletion)[0] == 200
        result = await rebuilt
        assert (result["uploads"], result["uploads_lost"]) == (3, 0)
        audited = (await _ask(admin, "GET", "/v1/data/audit"))[1]["items"]
        assert [e["target_id"] for e in audited if e["action"] == "delete_upload"] == [upload_id]

    run(_with(config, body))


def test_retention_gives_way_to_a_new_index_and_is_finished_with_it(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver_module, "DELETE_SECONDS", 0)
    config = make_config(tmp_path)
    _stored(config, names=1000)
    deletes, asked, steps = WardriveDatabase.delete_rows_sync, threading.Event(), []

    def delete(self, *args, **more):
        steps.append(args)
        if len(steps) > 1:
            assert asked.wait(10)
        return deletes(self, *args, **more)

    monkeypatch.setattr(WardriveDatabase, "delete_rows_sync", delete)

    async def body(_ingest, admin, receiver):
        for entry in receiver._archive.entries_sync():
            metadata = json.loads((entry / "metadata.json").read_text())
            metadata["received_at"] = "2020-01-01T00:00:00+00:00"
            (entry / "metadata.json").write_text(json.dumps(metadata))
        with receiver.database._connect() as db:
            db.execute("UPDATE uploads SET received_at='2020-01-01T00:00:00+00:00'")
        retention = asyncio.create_task(receiver.purge_expired())
        await _until(lambda: len(steps) > 1)
        rebuilt = asyncio.create_task(_rebuilt(admin, receiver))
        await _until(lambda: receiver.refusal == INDEX_BEING_REBUILT)
        asked.set()
        assert (await retention)["complete"] is False and len(steps) == 2
        assert (await rebuilt)["uploads"] == 0
        assert receiver._last_purge["complete"] is True
        assert receiver.database.stats_sync()["uploads"] == 0
        audited = (await _ask(admin, "GET", "/v1/data/audit"))[1]["items"]
        assert sum(entry["action"] == "retention_purge" for entry in audited) == 4

    run(_with(config, body))


def test_an_upload_that_waits_for_its_turn_is_told_that_there_is_no_index(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    token = _stored(config)
    go_on = threading.Event()
    begins = rebuild_module.Rebuild.begin_sync

    def slowly(self):
        assert go_on.wait(10)
        return begins(self)

    monkeypatch.setattr(rebuild_module.Rebuild, "begin_sync", slowly)

    async def body(ingest, admin, receiver):
        with monkeypatch.context() as patch:
            # As if it had been given up between the last check and its turn.
            patch.setattr(Receiver, "refusal", property(lambda self: None))
            assert (await _ask(admin, **REBUILD))[0] == 202
            await _until(lambda: receiver._db is None)
            headers = {**bearer(token), "Content-Type": "text/csv"}
            async with ingest.post(INGEST_PATH, data=CSV_UPLOAD, headers=headers) as response:
                assert (response.status, await response.json()) == BUILDING
                assert response.headers["Retry-After"]
        go_on.set()
        await receiver._rebuilding

    run(_with(config, body))


def test_retention_is_finished_when_there_is_an_index_again(tmp_path):
    """Without one it cannot say that all is done, and Home Assistant shows that as a problem."""
    config = make_config(tmp_path)
    _stored(config)
    _garble(_index(config))

    async def body(_ingest, admin, receiver):
        assert (await _ask(admin, "POST", "/v1/retention/run"))[1]["complete"] is False
        assert (await _rebuilt(admin, receiver))["state"] == "done"
        last = (await _ask(admin, "GET", "/v1/status"))[1]["last_retention_run"]
        assert (last["complete"], last["uploads_purged"]) == (True, 0)

    run(_with(config, body))


def test_a_link_in_the_archive_stops_neither_retention_nor_a_rebuild(tmp_path):
    config = make_config(tmp_path)
    _stored(config)
    _garble(_index(config))
    root = config.storage.data_dir / "archive" / "incoming"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "metadata.json").write_text('{"received_at":"2020-01-01T00:00:00+00:00"}')
    link = root / "2020-01-01" / ("a" * 32)
    link.parent.mkdir()
    link.symlink_to(elsewhere)

    async def body(_ingest, admin, receiver):
        # The retention run is the one of a rebuild as well.
        assert (await _ask(admin, "POST", "/v1/retention/run"))[0] == 200
        assert (await _rebuilt(admin, receiver))["uploads"] == 4

    run(_with(config, body))
    assert (elsewhere / "metadata.json").exists()


def test_a_deletion_of_many_rows_ends_a_look_which_then_begins_again(tmp_path, monkeypatch):
    """Whoever reads keeps the write-ahead log from being emptied, on a disk that may be full."""
    monkeypatch.setattr(receiver_module, "DELETE_SECONDS", 0)  # one block for each step
    config = make_config(tmp_path)
    _stored(config, names=1000)
    looks, deletes = WardriveDatabase.look_over_sync, WardriveDatabase.delete_rows_sync
    begun = threading.Event()
    log = _index(config).with_name("wardrive.sqlite3-wal")
    answers, sizes = [], []

    def look(self, full, stop):
        with self._read():
            begun.set()
            while not answers and not stop():
                time.sleep(0.01)
        answers.append("" if stop() else looks(self, full, stop))
        return answers[-1]

    def delete(self, *args, **more):
        sizes.append(log.stat().st_size)
        return deletes(self, *args, **more)

    monkeypatch.setattr(WardriveDatabase, "look_over_sync", look)
    monkeypatch.setattr(WardriveDatabase, "delete_rows_sync", delete)

    async def body(_ingest, _admin, receiver):
        await asyncio.to_thread(begun.wait, 10)
        await receiver.detector.stop()  # it writes to the log too
        with receiver.database._connect() as db:
            db.execute("UPDATE uploads SET received_at='2020-01-01T00:00:00+00:00'")
        assert (await receiver.purge_expired())["uploads_purged"] == 4
        await receiver._looking
        assert answers == ["", "ok"] and receiver.refusal is None
        assert len(sizes) >= 16 and not any(sizes[2:])

    run(_with(config, body))


def test_the_limit_is_measured_with_the_index_that_is_in_use(tmp_path):
    """An upload that was refused says nothing of the index that is made after it."""
    config = make_config(tmp_path)
    token = _stored(config)

    async def body(ingest, admin, receiver):
        held = receiver.archive_bytes + receiver.database.size_sync()
        storage = replace(config.storage, max_archive_bytes=held)
        receiver.config = replace(config, storage=storage)
        assert (await _upload(ingest, token, "new"))[0] == 507
        assert (await _ask(admin, "GET", "/v1/status"))[1]["quota_reached"] == 1
        # Nothing was refused of the reviews, so they and the audit log take more room.
        receiver.config = replace(config, storage=replace(storage, max_archive_bytes=2 * held))
        assert (await _rebuilt(admin, receiver))["state"] == "done"
        assert (await _ask(admin, "GET", "/v1/status"))[1]["quota_reached"] == 0

    run(_with(config, body))


def test_the_status_is_given_while_the_index_goes_away(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    _stored(config)
    measures = WardriveDatabase.size_sync
    begun, go_on = threading.Event(), threading.Event()

    def slowly(self):
        begun.set()
        assert go_on.wait(10)
        return measures(self)

    async def body(_ingest, admin, receiver):
        with monkeypatch.context() as patch:
            patch.setattr(WardriveDatabase, "size_sync", slowly)
            asked = asyncio.create_task(_ask(admin, "GET", "/v1/status"))
            await asyncio.to_thread(begun.wait, 10)
            receiver._give_up_index("a page is wrong")
            go_on.set()
            status, said = await asked
        assert (status, said["index_damaged"]) == (200, 1)

    run(_with(config, body))


# -- when it fails ---------------------------------------------------------------------------


def test_too_little_room_is_said_before_anything_is_done(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    token = _stored(config)

    async def body(ingest, admin, receiver):
        needed = room.INDEX_FACTOR * receiver.archive_bytes
        monkeypatch.setattr(room, "free_bytes", lambda _directory: needed - 1)
        assert await _ask(admin, **REBUILD) == (507, {"error": NOT_ENOUGH_DISK_SPACE.code})
        monkeypatch.undo()
        assert (await _upload(ingest, token, "new"))[0] == 200

    run(_with(config, body))


def test_a_rebuild_leaves_the_system_its_room(tmp_path, monkeypatch):
    """It was reckoned beforehand, and what is in the files can take several times as much."""
    monkeypatch.setattr(receiver_module, "REBUILD_SECONDS", 0)  # one upload for each step
    config = make_config(tmp_path)
    config = replace(config, storage=replace(config.storage, min_free_bytes=2**30))
    token = _stored(config)
    free = iter([2**31, 2**31, 2**30, 2**30 - 1])
    indexes, done = WardriveDatabase.index_entry_sync, []

    def index(self, *args):
        done.append(args)
        return indexes(self, *args)

    monkeypatch.setattr(WardriveDatabase, "index_entry_sync", index)

    async def body(ingest, admin, receiver):
        with monkeypatch.context() as patch:
            patch.setattr(room, "free_bytes", lambda _directory: next(free, 0))
            assert (await _ask(admin, **REBUILD))[0] == 202
            await asyncio.wait_for(receiver._rebuilding, 30)
        assert receiver.rebuilt["error"] == NOT_ENOUGH_DISK_SPACE.code
        assert len(done) == 3 and not list(config.storage.data_dir.glob("*.new*"))
        assert (await _upload(ingest, token, "new"))[0] == 200

    run(_with(config, body))


@pytest.mark.parametrize("fault", ["log", "file"])
def test_an_index_that_is_not_whole_in_its_file_does_not_replace_the_old_one(
    tmp_path, monkeypatch, fault
):
    config = make_config(tmp_path)
    _stored(config)
    done = _rows(_index(config), WHAT_PEOPLE_DID)
    takes_over = WardriveDatabase.take_over_sync

    def take_over(self, *args):
        if fault == "log":  # Somebody reads, so the log cannot be emptied.
            readers.append(sqlite3.connect(self.path, check_same_thread=False))
            readers[0].execute("BEGIN")
            readers[0].execute("SELECT count(*) FROM uploads").fetchone()
        taken = takes_over(self, *args)
        if fault == "file":
            _damage(self.path, "observations")
        return taken

    readers: list[sqlite3.Connection] = []

    async def body(_ingest, admin, receiver):
        with monkeypatch.context() as patch:
            patch.setattr(WardriveDatabase, "take_over_sync", take_over)
            assert (await _rebuilt(admin, receiver))["error"] == "rebuild_failed"
        for reader in readers:
            reader.close()
        assert receiver.refusal is None
        assert (await _ask(admin, "GET", "/v1/data/uploads"))[1]["total"] == 4

    run(_with(config, body))
    assert _rows(_index(config), WHAT_PEOPLE_DID) == done


STEPS = ("begin_sync", "index_some_sync", "take_over_sync", "finish_sync")


@pytest.mark.parametrize("is_damaged", [False, True], ids=["sound", "damaged"])
@pytest.mark.parametrize("step", STEPS)
def test_a_rebuild_that_fails_leaves_the_index_as_it_was(tmp_path, monkeypatch, step, is_damaged):
    config = make_config(tmp_path)
    token = _stored(config)
    if is_damaged:
        _damage(_index(config), "observations")

    def fails(_self, *_args):
        raise OSError(28, "No space left on device")

    async def body(ingest, admin, receiver):
        if is_damaged:
            await _until(lambda: receiver.refusal == INDEX_DAMAGED)
        await receiver.detector.stop()  # what it writes is no part of this
        before = _index(config).read_bytes()
        with monkeypatch.context() as patch:
            patch.setattr(rebuild_module.Rebuild, step, fails)
            result = await _rebuilt(admin, receiver)
        assert result == {"state": "failed", "error": NOT_ENOUGH_DISK_SPACE.code}
        assert _index(config).read_bytes() == before
        assert not list(config.storage.data_dir.glob("*.new*"))
        answer = await _upload(ingest, token, "new")
        assert answer == DAMAGED if is_damaged else answer[0] == 200
        assert is_damaged or receiver.database is receiver._kept_open
        # And it can be tried again.
        assert (await _rebuilt(admin, receiver))["state"] == "done"

    run(_with(config, body))


@pytest.mark.parametrize("call", range(1, 12))
@pytest.mark.parametrize("restart", [False, True], ids=["asked again", "restarted"])
def test_an_index_is_there_whenever_the_replacement_is_cut_off(
    tmp_path, monkeypatch, call, restart
):
    """The n-th change to the disk while the new index takes its place fails, and all after it."""
    config = make_config(tmp_path)
    _stored(config)
    seen, done = (_rows(_index(config), query) for query in (WHAT_WAS_SEEN, WHAT_PEOPLE_DID))
    calls = 0

    class Disk:
        def __getattr__(self, name):
            real = getattr(os, name)
            if name not in ("rename", "replace", "fsync"):
                return real

            def counted(*args):
                nonlocal calls
                calls += 1
                if calls >= call:
                    raise OSError(5, "Input/output error")
                return real(*args)

            return counted

    async def body(_ingest, admin, receiver):
        with monkeypatch.context() as patch:
            finishes = rebuild_module.Rebuild.finish_sync

            def finish(self):
                for module in (rebuild_module, receiver_module.ArchiveStore.__module__):
                    patch.setattr(
                        module if not isinstance(module, str) else f"{module}.os",
                        *(("os", Disk()) if not isinstance(module, str) else (Disk(),)),
                    )
                return finishes(self)

            patch.setattr(rebuild_module.Rebuild, "finish_sync", finish)
            result = await _rebuilt(admin, receiver)
        if receiver.refusal is None:
            # The old index may still be in use. What is written in it now has to stay.
            change = {"note": "later", "review_status": "new", "map_excluded": False}
            assert (await _ask(admin, "PATCH", "/v1/data/observations/1", json=change))[0] == 200
            done[:] = _rows(_index(config), WHAT_PEOPLE_DID)
            assert len(done) in (3, 4)
        if not restart and result["state"] == "failed":
            await _rebuilt(admin, receiver)

    run(_with(config, body))

    async def after(_ingest, _admin, receiver):
        await receiver._looking
        assert receiver.refusal is None

    run(_with(config, after))
    assert _rows(_index(config), WHAT_WAS_SEEN) == seen
    assert _rows(_index(config), WHAT_PEOPLE_DID) == done


def test_the_new_index_is_on_the_disk_before_it_gets_its_name(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    _stored(config)
    calls = []

    class Disk:
        def __getattr__(self, name):
            real = getattr(os, name)

            def noted(what, *args):
                path = os.readlink(f"/proc/self/fd/{what}") if name == "fsync" else str(what)
                calls.append((name, Path(path).name))
                return real(what, *args)

            return noted if name in ("replace", "fsync") else real

    async def body(_ingest, admin, receiver):
        with monkeypatch.context() as patch:
            patch.setattr(rebuild_module, "os", Disk())
            assert (await _rebuilt(admin, receiver))["state"] == "done"

    run(_with(config, body))
    name = _index(config).name
    assert calls == [
        ("fsync", name + ".new"),
        ("replace", name + ".new"),
        ("replace", name + ".ready"),
    ]


def test_the_log_of_the_old_index_never_meets_the_new_one(tmp_path):
    """The power went between the move of the old index and that of its log."""
    config = make_config(tmp_path)
    _stored(config)
    index = _index(config)
    log = index.with_name(index.name + "-wal")
    done = _rows(index, WHAT_PEOPLE_DID)
    shutil.copy(index, index.with_name(index.name + ".ready"))
    with closing(sqlite3.connect(index)) as db:
        db.execute("UPDATE observations SET note='of the old one'")
        db.commit()
        left = log.read_bytes()
        assert left
    index.unlink()
    log.write_bytes(left)

    async def body(_ingest, _admin, receiver):
        await receiver._looking
        assert receiver.refusal is None

    run(_with(config, body))
    assert _rows(index, WHAT_PEOPLE_DID) == done


def test_a_start_throws_half_an_index_away(tmp_path):
    config = make_config(tmp_path)
    _stored(config)
    half = _index(config).with_name("wardrive.sqlite3.new")
    half.write_bytes(b"half")
    half.with_name(half.name + "-wal").write_bytes(b"half")

    async def body(_ingest, _admin, receiver):
        assert len(receiver.database.upload_ids_sync()) == 4

    run(_with(config, body))
    assert not list(config.storage.data_dir.glob("*.new*"))
