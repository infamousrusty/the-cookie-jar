"""What reads the index never waits for what writes to it (ADR-0040).

An upload of a hundred thousand records takes a small machine many seconds. The app's
page, the map and the sensors in Home Assistant ask questions meanwhile.
"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial, partialmethod
from pathlib import Path

import pytest

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer
from service_helpers import CSV_UPLOAD, INGEST_PATH, bearer, make_config, run

from wardrive_receiver import database as database_module
from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.detection.model import Found, Upload
from wardrive_receiver.detection.store import key_of, put
from wardrive_receiver.detection.wifi import TWIN
from wardrive_receiver.map_layers import Area
from wardrive_receiver.service import server
from wardrive_receiver.service.admin import build_admin_app
from wardrive_receiver.service.ingest import build_ingest_app
from wardrive_receiver.service.receiver import Receiver

UPLOAD = "a" * 32
ADDRESS = "AA:BB:CC:DD:EE:FF"
WORLD = Area(south=-90, west=-180, north=90, east=180)
SECONDS = 10  # until something that must not wait is said to be waiting

# Every method that asks the index something, and a question for it.
READS = {
    "_archived_sync": {},
    "device_profiles_sync": {},
    "device_profile_sync": {"mac": ADDRESS, "technology": "WIFI"},
    "map_sessions_sync": {},
    "annotated_sync": {},
    "upload_exists_sync": {"upload_id": UPLOAD},
    "integrity_check_sync": {},
    "look_over_sync": {},
    "size_sync": {},
    "oldest_upload_sync": {"fmt": "csv", "but_not_from": "nobody"},
    "stats_sync": {},
    "lookup_sets_sync": {},
    "list_uploads_sync": {},
    "get_upload_sync": {"upload_id": UPLOAD},
    "list_observations_sync": {},
    "map_summary_sync": {},
    "map_view_sync": {"area": WORLD, "zoom": 3, "limit": 100},
    "map_tracks_sync": {"area": WORLD, "limit": 5},
    "_drives_in_sync": {"area": WORLD, "limit": 5, "filters": {}},
    "_drive_fixes_sync": {"upload_id": UPLOAD},
    "get_observation_sync": {"observation_id": 1},
    "upload_ids_sync": {},
    "uploads_received_before_sync": {"cutoff": datetime(2030, 1, 1, tzinfo=UTC)},
    "audit_log_sync": {},
    "count_waiting_sync": {},
    "finding_keys_sync": {},
    "finding_sync": {"key": key_of(TWIN.id, "one")},
    "findings_sync": {},
    "look_for_findings_sync": {},
    "new_findings_sync": {"keys": [key_of(TWIN.id, "one")]},
    "senders_sync": {"since": datetime(2030, 1, 1, tzinfo=UTC)},
    "export_observations_sync": {},
}
# ``_stored_version_sync`` is asked at the start only, before there is an index to read.
WRITES = {
    "_reload_lookup_data_sync",
    "_say_of_archive_sync",
    "_stored_version_sync",
    "audit_action_sync",
    "canonicalise_observation_times_sync",
    "canonicalise_receipt_times_sync",
    "check_archive_sync",
    "close_sync",
    "decide_sync",
    "delete_rows_sync",
    "delete_upload_sync",
    "empty_log_sync",
    "forget_audit_sync",
    "forget_devices_sync",
    "index_entry_sync",
    "ingest_upload_sync",
    "initialize_sync",
    "keep_annotations_sync",
    "keep_open_sync",
    "put_decisions_sync",
    "reload_lookup_lists_sync",
    "remember_devices_sync",
    "restore_archive_sync",
    "rewrite_searches_sync",
    "say_all_filed_sync",
    "store_findings_sync",
    "take_over_sync",
    "update_observation_sync",
}


def _drive(names: int = 40) -> bytes:
    rows = [
        f"{ADDRESS},Example {n},WIFI,2026-10-12 00:{n:02d}:00,{0.01 * n:.3f},0.5,-58,8"
        for n in range(names)
    ]
    head = "MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters"
    return "\n".join([head, *rows]).encode()


def _about(upload_id: str = UPLOAD) -> dict[str, str]:
    return {
        "submission_id": upload_id,
        "format": "csv",
        "received_at": "2026-10-12T01:00:00+00:00",
    }


@pytest.fixture
def db(tmp_path) -> WardriveDatabase:
    database = WardriveDatabase(tmp_path / "index.sqlite3")
    database.initialize_sync()
    assert database.ingest_upload_sync(_drive(), _about(), "incoming/x/a") == 40
    _write_on(database, 5, "a note")
    at = _about()["received_at"]
    found = Found(TWIN, "WIFI", "one", "Seen.", at, at, 1)
    with database._connect() as writer:
        put(writer, Upload(UPLOAD, "van", "Van", at), [found])
        writer.execute("DELETE FROM examined")
    return database


def _write_on(database: WardriveDatabase, number: int, note: str) -> int | None:
    return database.update_observation_sync(
        number, note=note, review_status="new", map_excluded=False, folder_of=lambda _place: None
    )


def _in_a_thread(work, seconds: float = SECONDS):
    """What the work gives, or a failure if it is not done in time."""
    done: list[object] = []
    thread = threading.Thread(target=lambda: done.append(work()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert done, "it waited"
    return done[0]


@contextmanager
def _something_writes(db: WardriveDatabase) -> Iterator[sqlite3.Connection]:
    """A writer that has stored a second upload and has not finished."""
    with db._operation_lock:
        writer = sqlite3.connect(db.path, isolation_level=None)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE uploads SET source_name='half stored'")
            writer.execute("DELETE FROM observations WHERE source_row>10")
            yield writer
            writer.execute("ROLLBACK")
        finally:
            writer.close()


def test_every_method_is_known_to_read_or_to_write():
    methods = {name for name in vars(WardriveDatabase) if name.endswith("_sync")}
    assert methods == READS.keys() | WRITES
    assert not READS.keys() & WRITES


@pytest.mark.parametrize("name", READS)
def test_a_question_is_answered_while_something_writes(db, name):
    ask = partial(getattr(db, name), **READS[name])
    before = ask()
    assert before not in (None, [], {}, False), "the question says nothing"
    with _something_writes(db):
        assert _in_a_thread(ask) == before


def test_everything_in_one_answer_is_of_one_moment(db):
    with db._read() as reading:
        count = partial(reading.execute, "SELECT COUNT(*) FROM observations")
        db.ingest_upload_sync(_drive(3), _about("b" * 32), "incoming/x/b")
        assert count().fetchone()[0] == 40
    assert db.stats_sync()["observations"] == 43


def test_what_reads_cannot_write(db):
    with db._read() as reading, pytest.raises(sqlite3.OperationalError, match="readonly"):
        reading.execute("DELETE FROM observations")


# -- an upload in the making ---------------------------------------------------------


def test_a_change_waits_only_while_an_upload_is_stored(db, monkeypatch):
    """Not while its rows are made, which is most of the work."""
    making, go_on = threading.Event(), threading.Event()
    make = database_module.normalise_record

    def slowly(*args):
        making.set()
        assert go_on.wait(SECONDS)
        return make(*args)

    monkeypatch.setattr(database_module, "normalise_record", slowly)
    stored: list[object] = []
    upload = threading.Thread(
        target=lambda: stored.append(db.ingest_upload_sync(_drive(), _about("b" * 32), "b"))
    )
    upload.start()
    try:
        assert making.wait(SECONDS)
        assert _in_a_thread(partial(_write_on, db, 1, "seen")) == 0
        assert db.get_observation_sync(1)["note"] == "seen"
    finally:
        go_on.set()
        upload.join(SECONDS)
    assert stored == [40]


@pytest.mark.parametrize("block", [1, 3, 1000])
def test_the_size_of_a_block_changes_nothing(tmp_path, monkeypatch, block):
    monkeypatch.setattr(database_module, "BLOCK_ROWS", block)
    db = WardriveDatabase(tmp_path / "index.sqlite3")
    db.initialize_sync()
    head = "MAC,SSID,Type"
    rows = [
        "02:00:00:00:00:01,Example,WIFI",
        "02:00:00:00:00:02,,WIFI",  # asks not to be mapped, in a later row
        "02:00:00:00:00:01,Example again,WIFI",
        "02:00:00:00:00:01,Example,BLE",
        "02:00:00:00:00:02,Example_nomap,WIFI",
        ",No address,WIFI",
        "02:00:00:00:00:03,Third,WIFI",
    ]
    count, new = db.ingest_upload_sync(
        "\n".join([head, *rows]).encode(), _about(), "x", include_new_devices=True
    )
    assert count == 7
    assert [(device["mac"][-2:], device["technology"], device["ssid"]) for device in new] == [
        ("01", "WIFI", "Example"),
        ("01", "BLE", "Example"),
        ("03", "WIFI", "Third"),
    ]
    items = db.list_observations_sync()["items"]
    shown = [item["ssid"] for item in sorted(items, key=lambda item: item["source_row"])]
    assert shown == [row.split(",")[1] or None for row in rows]
    # All of them are known now.
    again = db.ingest_upload_sync(
        "\n".join([head, *rows]).encode(), _about("b" * 32), "y", include_new_devices=True
    )
    assert again == (7, [])


def test_an_upload_that_fails_half_way_leaves_nothing(db, monkeypatch):
    monkeypatch.setattr(database_module, "BLOCK_ROWS", 10)
    looked = 0

    def look_for(_self, _db, _rows):
        nonlocal looked
        looked += 1
        if looked == 3:
            raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(database_module._NewDevices, "look_for", look_for)
    with pytest.raises(sqlite3.OperationalError):
        db.ingest_upload_sync(_drive(), _about("b" * 32), "b", include_new_devices=True)
    assert db.upload_ids_sync() == {UPLOAD}
    assert db.stats_sync()["observations"] == 40


# -- the service ---------------------------------------------------------------------


def _served(tmp_path: Path, body):
    async def scenario():
        receiver = Receiver(make_config(tmp_path))
        await receiver.start()
        client = TestClient(TestServer(build_admin_app(receiver)))
        await client.start_server()
        try:
            _, token = await receiver.add_source("Node North")
            await receiver.accept(
                token=token,
                source=receiver.authenticate(token),
                payload=CSV_UPLOAD,
                content_type="text/csv",
                idempotency_key=None,
            )
            return await asyncio.wait_for(body(client, receiver), 3 * SECONDS)
        finally:
            await client.close()
            await receiver.stop()

    return run(scenario())


QUESTIONS = (
    "/v1/status",
    "/v1/data/stats",
    "/v1/data/uploads",
    "/v1/data/uploads/{upload}",
    "/v1/data/observations",
    "/v1/data/observations/1",
    "/v1/data/devices",
    f"/v1/data/devices/profile?technology=WIFI&address={ADDRESS}",
    "/v1/data/sessions",
    "/v1/data/audit",
    "/v1/data/map/summary",
    "/v1/data/map/view?south=-80&west=-170&north=80&east=170&zoom=3",
    "/v1/data/map/tracks?south=-80&west=-170&north=80&east=170",
    "/v1/data/searches",
    "/v1/data/lookups",
    "/v1/data/signatures",
    "/v1/data/health",
)


def test_the_page_is_answered_while_every_worker_for_writing_is_busy(tmp_path):
    async def body(client, receiver):
        busy, go_on = threading.Barrier(3), threading.Event()

        def work() -> None:
            busy.wait(SECONDS)
            with receiver.database._operation_lock:
                go_on.wait(SECONDS)

        working = [asyncio.create_task(receiver.change(work)) for _ in range(2)]
        await asyncio.to_thread(busy.wait, SECONDS)
        try:
            (upload,) = receiver.database.upload_ids_sync()
            for question in QUESTIONS:
                asked = client.get(question.format(upload=upload))
                response = await asyncio.wait_for(asked, SECONDS / 2)
                assert response.status == 200, (question, await response.text())
        finally:
            go_on.set()
            await asyncio.gather(*working)

    _served(tmp_path, body)


def test_what_answers_and_leaves_a_note_of_it_reads_beside_an_upload_too(tmp_path, monkeypatch):
    """An export, an original and the diagnostics wait only to say that they were made."""
    threads: dict[str, str] = {}
    for name in READS:
        method = getattr(WardriveDatabase, name)

        def noted(*args, _name=name, _method=method, **kwargs):
            threads[_name] = threading.current_thread().name
            return _method(*args, **kwargs)

        monkeypatch.setattr(WardriveDatabase, name, noted)

    async def body(client, receiver):
        (upload,) = receiver.database.upload_ids_sync()
        everything = {"format": "csv", "profile": "share_safe", "filters": {}}
        for asked, read in (
            (client.post("/v1/data/export", json=everything), "export_observations_sync"),
            (client.post(f"/v1/data/uploads/{upload}/original"), "get_upload_sync"),
            (client.get("/v1/diagnostics"), "stats_sync"),
        ):
            threads.clear()
            response = await asked
            assert response.status == 200, await response.text()
            assert threads[read].startswith("receiver-read")

    _served(tmp_path, body)


def test_an_export_does_not_hold_up_the_next_question(tmp_path):
    async def body(client, receiver):
        reading, go_on = threading.Event(), threading.Event()

        def export() -> None:
            reading.set()
            go_on.wait(SECONDS)

        exporting = asyncio.create_task(receiver.read(export))
        await asyncio.to_thread(reading.wait, SECONDS)
        try:
            answer = await asyncio.wait_for(client.get("/v1/data/stats"), SECONDS / 2)
            assert answer.status == 200
        finally:
            go_on.set()
            await exporting

    _served(tmp_path, body)


def test_an_upload_does_not_wait_for_those_who_read(tmp_path):
    """Two exports, the receiver's own look at the whole index and an administrator's."""

    async def body(client, receiver):
        reading, go_on = threading.Barrier(5), threading.Event()

        def read() -> None:
            reading.wait(SECONDS)
            go_on.wait(SECONDS)

        busy = [
            asyncio.create_task(ask(read))
            for ask in (receiver.read, receiver.read, receiver.look_over, receiver.look_over)
        ]
        await asyncio.to_thread(reading.wait, SECONDS)
        ingest = TestClient(TestServer(build_ingest_app(receiver, receiver.config.ingest)))
        await ingest.start_server()
        try:
            _, token = await receiver.add_source("Node South")
            sent = ingest.post(
                INGEST_PATH, data=CSV_UPLOAD, headers={**bearer(token), "Content-Type": "text/csv"}
            )
            assert (await asyncio.wait_for(sent, SECONDS / 2)).status == 200
        finally:
            go_on.set()
            await asyncio.gather(*busy)
            await ingest.close()

    _served(tmp_path, body)


def test_a_look_at_all_of_the_index_holds_up_no_question(tmp_path, monkeypatch):
    """The receiver has one at each start, and an administrator can ask for another."""
    looks = [WardriveDatabase.look_over_sync, WardriveDatabase.integrity_check_sync]
    looking, go_on = threading.Barrier(3), threading.Event()

    def slowly(self, *args, _look, **kwargs):
        looking.wait(SECONDS)
        go_on.wait(SECONDS)
        return _look(self, *args, **kwargs)

    for look in looks:
        monkeypatch.setattr(WardriveDatabase, look.__name__, partialmethod(slowly, _look=look))

    async def body(client, receiver):
        asked = asyncio.create_task(client.get("/v1/data/health"))
        await asyncio.to_thread(looking.wait, SECONDS)
        try:
            for question in ("/v1/status", "/v1/data/stats"):
                answer = await asyncio.wait_for(client.get(question), SECONDS / 2)
                assert answer.status == 200
        finally:
            go_on.set()
            assert (await asked).status == 200
            await receiver._looking

    _served(tmp_path, body)


def test_a_change_does_not_wait_for_those_who_read(tmp_path):
    async def body(client, receiver):
        reading, go_on = threading.Barrier(3), threading.Event()

        def read() -> None:
            reading.wait(SECONDS)
            go_on.wait(SECONDS)

        both = [asyncio.create_task(receiver.read(read)) for _ in range(2)]
        await asyncio.to_thread(reading.wait, SECONDS)
        try:
            made = client.post("/v1/data/searches", json={"name": "All", "filters": {}})
            made = await asyncio.wait_for(made, SECONDS / 2)
            assert made.status == 201
            path = f"/v1/data/searches/{(await made.json())['id']}"
            changed = client.put(path, json={"name": "Every", "filters": {}})
            assert (await asyncio.wait_for(changed, SECONDS / 2)).status == 200
            gone = client.delete(path)
            assert (await asyncio.wait_for(gone, SECONDS / 2)).status == 200
        finally:
            go_on.set()
            await asyncio.gather(*both)

    _served(tmp_path, body)


def test_the_threads_end_with_the_service(tmp_path):
    pools = []  # kept, or its threads would end with the pool itself

    async def body(client, receiver):
        pools.extend([receiver._readers, receiver._executor])
        assert (await client.get("/v1/status")).status == 200
        assert any(thread.name.startswith("receiver-read") for thread in threading.enumerate())

    _served(tmp_path, body)
    left = [thread.name for thread in threading.enumerate() if thread.name.startswith("receiver")]
    assert left == []


def test_what_changes_something_leaves_the_readers_free(tmp_path):
    """It can wait for an upload, and two of them would hold up every question."""

    async def body(client, receiver):
        change = {"note": "", "review_status": "new", "map_excluded": False}
        with receiver.database._operation_lock:
            waiting = [
                asyncio.create_task(client.patch("/v1/data/observations/1", json=change))
                for _ in range(3)
            ]
            await asyncio.sleep(0.2)
            answer = await asyncio.wait_for(client.get("/v1/data/observations/1"), SECONDS / 2)
            assert answer.status == 200
            assert not any(task.done() for task in waiting)
        assert {(await task).status for task in waiting} == {200}

    _served(tmp_path, body)


def test_threads_give_way_after_a_short_turn(tmp_path, monkeypatch):
    """A question gives way many times, and waits one turn of the upload each time."""

    class Asked(Exception):
        """The service was about to be made."""

    def service(*_args, **_kwargs):
        raise Asked(sys.getswitchinterval())

    monkeypatch.setattr(server, "Service", service)
    before = sys.getswitchinterval()
    try:
        with pytest.raises(Asked) as asked:
            run(server.run(make_config(tmp_path)))
    finally:
        sys.setswitchinterval(before)
    assert asked.value.args[0] == pytest.approx(server.THREAD_TURN)
    assert server.THREAD_TURN <= 0.001
