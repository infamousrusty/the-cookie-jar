"""A full disk: the receiver starts, says so, deletes what is due and goes on by itself."""

from __future__ import annotations

import asyncio
import errno
import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from service_helpers import CSV_UPLOAD, INGEST_PATH, bearer, make_config, run

from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service import room
from wardrive_receiver.service.admin import build_admin_app
from wardrive_receiver.service.errors import NOT_ENOUGH_DISK_SPACE, Unavailable
from wardrive_receiver.service.ingest import build_ingest_app
from wardrive_receiver.service.receiver import Receiver

MIB = 1024 * 1024
FULL = (507, {"error": NOT_ENOUGH_DISK_SPACE.code})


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


def _floor(config, mib: int):
    return replace(config, storage=replace(config.storage, min_free_bytes=mib * MIB))


# -- the floor ----------------------------------------------------------------------


def test_an_upload_leaves_the_system_its_room(tmp_path, monkeypatch):
    """The Supervisor makes no backup and installs no update with less than 2 GB."""
    config = _floor(make_config(tmp_path), 100)
    free = 1024 * MIB
    monkeypatch.setattr(room, "free_bytes", lambda _directory: free)

    async def body(ingest, admin, receiver):
        nonlocal free
        _, token = await receiver.add_source("Node North")
        assert (await _upload(ingest, token))[0] == 200
        assert (await _ask(admin, "GET", "/v1/status"))[1]["disk_full"] == 0

        free = 100 * MIB + room.UPLOAD_FACTOR * len(CSV_UPLOAD)
        assert (await _upload(ingest, token, "just"))[0] == 200
        free -= 1
        assert (await _ask(admin, "GET", "/v1/status"))[1]["disk_full"] == 0
        assert await _upload(ingest, token, "not") == FULL
        # A smaller one would be taken. An administrator is told all the same.
        assert (await _ask(admin, "GET", "/v1/status"))[1]["disk_full"] == 1
        document = (await _ask(admin, "GET", "/v1/diagnostics"))[1]
        assert document["process"]["refusing_uploads"] == NOT_ENOUGH_DISK_SPACE.code
        # The node may still ask, and is told as soon as nothing at all would be taken.
        check = {"headers": bearer(token)}
        assert (await _ask(ingest, "GET", INGEST_PATH, **check))[0] == 200
        free = 100 * MIB - 1
        assert await _ask(ingest, "GET", INGEST_PATH, **check) == FULL
        status = (await _ask(admin, "GET", "/v1/status"))[1]
        assert (status["disk_full"], status["free_bytes"]) == (1, free)
        assert status["min_free_bytes"] == 100 * MIB
        # Only uploads need room. What is there can be looked at, and deleted.
        assert (await _ask(admin, "GET", "/v1/data/uploads"))[1]["total"] == 2
        assert (await _ask(admin, "POST", "/v1/retention/run"))[1]["complete"] is True

    run(_with(config, body))


def test_an_administrator_is_not_told_every_other_minute(tmp_path, monkeypatch):
    """What is free goes up and down by itself, around the floor as well."""
    config = _floor(make_config(tmp_path), 100)
    free = 0
    monkeypatch.setattr(room, "free_bytes", lambda _directory: free)

    async def body(ingest, admin, receiver):
        nonlocal free
        _, token = await receiver.add_source("Node North")

        async def is_full_with(bytes_free):
            nonlocal free
            free = bytes_free
            return (await _ask(admin, "GET", "/v1/status"))[1]["disk_full"]

        floor = 100 * MIB
        assert await is_full_with(floor) == 0
        assert await is_full_with(floor - 1) == 1
        assert await is_full_with(floor + room.MARGIN - 1) == 1
        assert await is_full_with(floor + room.MARGIN) == 0
        assert await is_full_with(floor) == 0
        # An upload that needs more than the margin is waited for.
        monkeypatch.setattr(room, "UPLOAD_FACTOR", 2 * room.MARGIN // len(CSV_UPLOAD) + 1)
        needed = room.UPLOAD_FACTOR * len(CSV_UPLOAD)
        assert await _upload(ingest, token) == FULL
        assert await is_full_with(floor + needed - 1) == 1
        assert await is_full_with(floor + needed) == 0
        assert (await _upload(ingest, token))[0] == 200

    run(_with(config, body))


def test_nothing_of_a_refused_upload_is_read_or_counted(tmp_path, monkeypatch):
    config = _floor(make_config(tmp_path), 100)

    async def body(ingest, _admin, receiver):
        _, token = await receiver.add_source("Node North", 1)
        monkeypatch.setattr(room, "free_bytes", lambda _directory: 0)
        before = (config.storage.data_dir / "sources.json").read_bytes()
        reader, writer = await asyncio.open_connection("127.0.0.1", ingest.port)
        writer.write(
            f"POST {INGEST_PATH} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n"
            "Content-Length: 1000\r\nExpect: 100-continue\r\n\r\n".encode()
        )
        answer = await reader.read(12)
        writer.close()
        assert answer == b"HTTP/1.1 507"
        assert (config.storage.data_dir / "sources.json").read_bytes() == before
        monkeypatch.undo()
        assert (await _upload(ingest, token))[0] == 200

    run(_with(config, body))


def test_a_body_without_a_size_is_measured_before_it_is_stored(tmp_path, monkeypatch):
    config = _floor(make_config(tmp_path), 0)

    async def body(ingest, _admin, receiver):
        _, token = await receiver.add_source("Node North")
        monkeypatch.setattr(
            room, "free_bytes", lambda _directory: room.UPLOAD_FACTOR * len(CSV_UPLOAD) - 1
        )

        async def parts():
            yield CSV_UPLOAD

        assert await _upload(ingest, token, payload=parts()) == FULL
        assert receiver.archive_bytes == 0

    run(_with(config, body))


# -- starting on a full disk ----------------------------------------------------------


class _FullDisk:
    """What a disk without a free byte does to the index: SQLite cannot open it."""

    def __init__(self, monkeypatch, room_for_index: int) -> None:
        self.used = 0
        self._needed = room_for_index
        self._data: Path | None = None
        opens = WardriveDatabase.initialize_sync

        def initialize(database):
            self._data = database.path.parent
            if self.free() < self._needed:
                err = sqlite3.OperationalError("disk I/O error")
                err.sqlite_errorcode = sqlite3.SQLITE_IOERR
                raise err
            return opens(database)

        monkeypatch.setattr(WardriveDatabase, "initialize_sync", initialize)
        monkeypatch.setattr(room, "free_bytes", lambda _directory: self.free())

    def free(self) -> int:
        """As much as has been deleted from the archive, and what is freed elsewhere."""
        archive = sum(path.stat().st_size for path in self._data.rglob("incoming/*/*/payload.*"))
        return max(0, self.capacity - archive)

    capacity = 0


def _age(config, days: int) -> None:
    """File what is in the archive as if it had arrived so long ago."""
    moment = datetime.now(UTC) - timedelta(days=days)
    root = config.storage.data_dir / "archive" / "incoming"
    for metadata in list(root.glob("*/*/metadata.json")):
        metadata.write_text(
            json.dumps({**json.loads(metadata.read_text()), "received_at": moment.isoformat()})
        )
    for day in list(root.iterdir()):
        day.rename(day.with_name(moment.strftime("%Y-%m-%d")))
    with sqlite3.connect(config.storage.data_dir / "wardrive.sqlite3") as db:
        db.execute(
            "UPDATE uploads SET received_at=?, archive_relative_path=replace("
            "archive_relative_path, substr(archive_relative_path, 10, 10), ?)",
            (moment.isoformat(), moment.strftime("%Y-%m-%d")),
        )
    db.close()


def _stored(config) -> str:
    async def body(ingest, _admin, receiver):
        _, token = await receiver.add_source("Node North")
        assert (await _upload(ingest, token))[0] == 200
        return token

    return run(_with(config, body))


def test_retention_makes_the_room_that_the_index_needs_to_be_opened(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    token = _stored(config)
    _age(config, 15)
    disk = _FullDisk(monkeypatch, room_for_index=1)
    disk.capacity = len(CSV_UPLOAD)

    async def body(ingest, admin, receiver):
        assert receiver.refusal is None
        # The row of the upload went the ordinary way, or goes with the next run.
        assert (await receiver.purge_expired())["complete"] is True
        assert receiver.database.upload_ids_sync() == set()
        disk.capacity = 10**9
        assert (await _upload(ingest, token, "two"))[0] == 200
        assert (await _ask(admin, "GET", "/v1/status"))[1]["integrity_warnings"] == 0

    run(_with(config, body))


def test_a_receiver_that_cannot_open_its_index_stays_up_and_tries_again(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(receiver_module, "ROOM_PAUSE", 0.05)
    caplog.set_level("INFO")
    config = make_config(tmp_path)
    token = _stored(config)
    disk = _FullDisk(monkeypatch, room_for_index=1)

    async def body(ingest, admin, receiver):
        assert await _upload(ingest, token, "two") == FULL
        status = (await _ask(admin, "GET", "/v1/status"))[1]
        assert (status["disk_full"], status["uploads"]) == (1, None)
        assert await _ask(admin, "GET", "/v1/data/uploads") == FULL
        assert await _ask(admin, "POST", "/v1/sources", json={"name": "two"}) == FULL
        assert len((await _ask(admin, "GET", "/v1/sources"))[1]["sources"]) == 1
        # Nothing is wrong with the index, so it is not made anew either.
        rebuild = {"confirm": "rebuild"}
        assert await _ask(admin, "POST", "/v1/data/rebuild", json=rebuild) == FULL
        document = (await _ask(admin, "GET", "/v1/diagnostics"))[1]
        assert document["process"]["refusing_uploads"] == NOT_ENOUGH_DISK_SPACE.code
        # What is not due is not deleted to make room.
        assert (await receiver.purge_expired())["complete"] is False
        assert receiver.archive_bytes > 0
        await asyncio.sleep(0.2)
        assert receiver.refusal == NOT_ENOUGH_DISK_SPACE

        disk.capacity = 10**9
        with pytest.raises(Unavailable):
            await receiver.rebuild()  # there is room now, and in a moment an index
        async with asyncio.timeout(10):
            while receiver.refusal is not None:
                await asyncio.sleep(0.02)
        assert (await _upload(ingest, token, "two"))[0] == 200
        assert (await _ask(admin, "GET", "/v1/data/uploads"))[1]["total"] == 2
        # And what retention could not do without the index is done now.
        await receiver._opening
        status = (await _ask(admin, "GET", "/v1/status"))[1]
        assert status["last_retention_run"]["complete"] is True
        assert (status["disk_full"], status["uploads"]) == (0, 2)

    run(_with(config, body))
    said = [record.getMessage() for record in caplog.records]
    assert sum("the disk is full" in line for line in said) == 1
    assert any("the disk works again, and the index is open" in line for line in said)


def test_nothing_of_a_newer_release_is_deleted_to_make_room(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    _stored(config)
    _age(config, 15)
    with sqlite3.connect(config.storage.data_dir / "wardrive.sqlite3") as db:
        db.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    db.close()
    _FullDisk(monkeypatch, room_for_index=1)

    async def body(_ingest, admin, receiver):
        assert receiver.refusal == NOT_ENOUGH_DISK_SPACE
        assert (await _ask(admin, "POST", "/v1/retention/run"))[1]["uploads_purged"] == 0
        assert len(receiver._archive.entries_sync()) == 1

    run(_with(config, body))


def test_another_fault_than_a_full_disk_still_stops_the_start(tmp_path, monkeypatch):
    def broken(_database):
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(WardriveDatabase, "initialize_sync", broken)

    async def start():
        await Receiver(make_config(tmp_path)).start()

    with pytest.raises(OSError, match="Input/output"):
        run(start())


@pytest.mark.parametrize(
    ("err", "expected"),
    [
        (OSError(errno.ENOSPC, "No space left on device"), True),
        (OSError(errno.EDQUOT, "Disk quota exceeded"), True),
        (OSError(errno.EACCES, "Permission denied"), False),
        (ValueError("something else"), False),
    ],
)
def test_what_a_full_disk_looks_like(tmp_path, err, expected):
    assert room.is_no_room(err, tmp_path) is expected


# -- on a disk that is full -------------------------------------------------------------


@contextmanager
def _small_disk(path: Path, mib: int):
    path.mkdir()
    size = f"size={mib}m,mode=700"
    if os.geteuid() != 0 or shutil.which("mount") is None:
        pytest.skip("a disk of its own needs the right to mount one")
    mounted = subprocess.run(
        ["mount", "-t", "tmpfs", "-o", size, "tmpfs", str(path)], check=False, capture_output=True
    )
    if mounted.returncode:
        pytest.skip("this system does not let a test mount a disk")
    try:
        yield path
    finally:
        subprocess.run(["umount", "--lazy", str(path)], check=True)


def _fill(path: Path) -> None:
    with path.open("ab", buffering=0) as handle:
        for size in (65536, 4096, 1):
            while True:
                try:
                    if handle.write(b"x" * size) < size:
                        break
                except OSError:
                    break


@pytest.mark.parametrize("is_due", [True, False], ids=["something is due", "nothing is due"])
def test_on_a_disk_without_a_free_byte(tmp_path, monkeypatch, is_due):
    monkeypatch.setattr(receiver_module, "ROOM_PAUSE", 0.05)
    # Its deletion from the archive makes room for a small part of the deletion of its rows.
    head = b"MAC,SSID,Type,Comment\n"
    payload = head + b"".join(
        b"02:00:00:00:%02x:%02x,Example,WIFI,%s\n" % (*divmod(n, 256), b"x" * 250)
        for n in range(1500)
    )
    with _small_disk(tmp_path / "disk", 16) as disk:
        config = make_config(disk)

        async def store(ingest, _admin, receiver):
            _, token = await receiver.add_source("Node North")
            assert (await _upload(ingest, token, payload=payload))[0] == 200
            return token

        token = run(_with(config, store))
        if is_due:
            _age(config, 15)
        filler = disk / "filler"
        _fill(filler)

        async def body(ingest, _admin, receiver):
            if not is_due:
                assert await _upload(ingest, token, "two") == FULL
                filler.unlink()
                async with asyncio.timeout(10):
                    while receiver.refusal is not None:
                        await asyncio.sleep(0.02)
            assert receiver.refusal is None
            await receiver.purge_expired()
            assert len(receiver.database.upload_ids_sync()) == (0 if is_due else 1)
            filler.unlink(missing_ok=True)
            assert (await _upload(ingest, token, "two"))[0] == 200

        run(_with(config, body))


def test_the_files_beside_the_index_stay_as_long_as_the_receiver_runs(tmp_path):
    """SQLite cannot read without them, and cannot make them on a full disk."""
    config = make_config(tmp_path)
    token = _stored(config)
    data = config.storage.data_dir

    def beside() -> dict[str, int]:
        return {path.name: path.stat().st_ino for path in data.glob("wardrive.sqlite3-*")}

    async def body(ingest, admin, receiver):
        await receiver._looking
        before = beside()
        assert set(before) == {"wardrive.sqlite3-wal", "wardrive.sqlite3-shm"}
        assert (await _upload(ingest, token, "two"))[0] == 200
        assert (await _ask(admin, "GET", "/v1/data/uploads"))[1]["total"] == 2
        assert beside() == before
        # Another index has files of its own.
        assert (await receiver.rebuild())["state"] == "running"
        await receiver._rebuilding
        assert receiver.rebuilt["state"] == "done" and set(beside()) == set(before)
        assert (await _upload(ingest, token, "three"))[0] == 200

    run(_with(config, body))
    assert beside() == {}


def test_a_disk_that_fills_up_while_the_receiver_runs(tmp_path):
    with _small_disk(tmp_path / "disk", 16) as disk:
        config = _floor(make_config(disk), 1)

        async def body(ingest, admin, receiver):
            _, token = await receiver.add_source("Node North")
            for number in range(3):
                assert (await _upload(ingest, token, str(number)))[0] == 200
            with receiver.database._connect() as db:
                db.execute("UPDATE uploads SET received_at='2020-01-01T00:00:00+00:00'")
            await receiver._looking
            deletes = WardriveDatabase.delete_rows_sync

            def delete(self, *args, **more):
                _fill(disk / "filler")  # Somebody else takes what the archive gave back.
                return deletes(self, *args, **more)

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(WardriveDatabase, "delete_rows_sync", delete)
                _fill(disk / "filler")
                await receiver.purge_expired()
                status, said = await _ask(admin, "GET", "/v1/status")
                assert (status, said["disk_full"]) == (200, 1) and said["uploads"] is not None
                assert await _upload(ingest, token, "more") == FULL
                # The files go, whatever becomes of their rows.
                for _ in range(3):
                    await receiver.purge_expired()
                assert len(receiver._archive.entries_sync()) <= 2
            (disk / "filler").unlink()
            assert (await receiver.purge_expired())["complete"] is True
            assert receiver.database.upload_ids_sync() == set()
            assert (await _upload(ingest, token, "more"))[0] == 200

        run(_with(config, body))


def test_an_upload_that_fills_the_disk_leaves_nothing_behind(tmp_path):
    """The room is reckoned beforehand, and somebody else can take it meanwhile."""
    with _small_disk(tmp_path / "disk", 16) as disk:
        config = make_config(disk)

        async def body(ingest, _admin, receiver):
            _, token = await receiver.add_source("Node North")
            assert (await _upload(ingest, token))[0] == 200
            before = receiver.archive_bytes
            filler = disk / "filler"
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(room, "free_bytes", lambda _directory: 10**9)
                _fill(filler)
                with filler.open("rb+") as handle:
                    handle.truncate(filler.stat().st_size - 64 * 1024)
                large = CSV_UPLOAD + b"02:00:00:00:00:01,Example,WIFI,,,,-50,\n" * 1000
                status, answer = await _upload(ingest, token, "two", large)
                assert (status, answer["error"]) == (500, "storage_error")
            filler.unlink()
            assert receiver.archive_bytes == before
            assert (await _upload(ingest, token, "two", large))[0] == 200
            await receiver.purge_expired()
            assert receiver.archive_bytes == receiver._archive.size_bytes_sync()
            assert receiver.database.integrity_check_sync()["ok"]

        run(_with(config, body))
