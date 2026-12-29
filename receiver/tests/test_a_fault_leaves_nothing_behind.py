"""The archive and the index agree again after the disk has failed at any one step.

``_Disk`` stands between the receiver and the operating system and lets the n-th call that
changes something fail, for every n that there is. What is asked each time is the same: who
was told "not stored" can send it again, who was told "stored" finds it, once, and what was
deleted is gone.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from service_helpers import CSV_UPLOAD, STREAM_UPLOAD, make_config, run

from wardrive_receiver import files as files_module
from wardrive_receiver import notes
from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.service import archive as archive_module
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service.errors import AdminError
from wardrive_receiver.service.receiver import IngestRejected, Receiver
from wardrive_receiver.service.state import StateError

DAY = timedelta(days=1)


class _Disk:
    """The modules ``os`` and ``shutil`` as the archive sees them, with faults."""

    CHANGES = ("open", "fsync", "rename", "replace", "rmtree", "mkdir")

    def __init__(self) -> None:
        self.calls = 0
        self.fails: range = range(0)
        self.to_the_disk: list[tuple[str, str]] = []  # each fsync and rename that worked
        self.written: dict[str, bytes] = {}  # what was in a file when it went to the disk

    def _count(self, name: str) -> None:
        self.calls += 1
        if self.calls in self.fails:
            raise OSError(5, f"Input/output error in {name}")

    def __getattr__(self, name: str):
        real = getattr(shutil if name == "rmtree" else os, name)
        if name not in self.CHANGES:
            return real

        def call(*args, **kwargs):
            ignores = kwargs.get("ignore_errors", False)
            try:
                self._count(name)
            except OSError:
                if ignores:
                    return None
                raise
            if name in ("fsync", "rename"):
                path = os.readlink(f"/proc/self/fd/{args[0]}") if name == "fsync" else args[0]
                self.to_the_disk.append((name, Path(path).name))
                if name == "fsync" and Path(path).is_file():
                    self.written[Path(path).name] = Path(path).read_bytes()
            return real(*args, **kwargs)

        return call

    @contextmanager
    def failing(self, first: int, *, for_good: bool = False):
        self.calls = 0
        self.fails = range(first, 10**6 if for_good else first + 1)
        try:
            yield
        finally:
            self.was_reached = self.calls >= first
            self.fails = range(0)


@pytest.fixture
def disk(monkeypatch) -> _Disk:
    disk = _Disk()
    monkeypatch.setattr(archive_module, "os", disk)
    monkeypatch.setattr(archive_module, "shutil", disk)
    monkeypatch.setattr(files_module, "os", disk)
    mkdir = Path.mkdir

    def counted(self, *args, **kwargs):
        disk._count("mkdir")
        return mkdir(self, *args, **kwargs)

    monkeypatch.setattr(archive_module.Path, "mkdir", counted)
    return disk


async def _with(tmp_path, body):
    receiver = Receiver(make_config(tmp_path))
    await receiver.start()
    try:
        return await body(receiver)
    finally:
        await receiver.stop()


async def _node(receiver):
    _, token = await receiver.add_source("Node North")
    return token


async def _send(receiver, token, payload=CSV_UPLOAD, key="one"):
    return await receiver.accept(
        token=token,
        source=receiver.authenticate(token),
        payload=payload,
        content_type="text/plain" if payload is STREAM_UPLOAD else "text/csv",
        idempotency_key=key,
    )


def _entries(receiver):
    return sorted(
        path.parent.name for path in receiver._archive.root.glob("incoming/*/*/metadata.json")
    )


def _agree(receiver, uploads):
    """The archive, the index and the running total say the same, and no work is left."""
    root = receiver._archive.root
    assert _entries(receiver) == sorted(uploads)
    assert receiver.database.upload_ids_sync() == set(uploads)
    assert receiver.archive_bytes == receiver._archive.size_bytes_sync()
    assert list((root / "staging").iterdir()) == []
    statuses = {item["integrity_status"] for item in receiver.database.list_uploads_sync()["items"]}
    assert statuses <= {"verified"}


def _each_step(disk, attempt, *, for_good):
    """Run ``attempt(step)`` with a fault at the first step, the second, … until none is left."""
    for step in range(1, 60):
        attempt(step)
        if not disk.was_reached:
            assert step > 3, "nothing has failed"
            return
    raise AssertionError("there is no end to it")


def test_an_upload_is_on_the_disk_before_anybody_hears_that_it_is_stored(tmp_path, disk):
    """Its files, the folder with their names, and only then the place where it belongs."""

    async def body(receiver):
        token = await _node(receiver)
        disk.to_the_disk.clear()
        await _send(receiver, token)
        [upload] = _entries(receiver)
        [day] = (receiver._archive.root / "incoming").iterdir()
        assert disk.to_the_disk == [
            ("fsync", "payload.csv"),
            ("fsync", "metadata.json"),
            ("fsync", upload),
            ("rename", upload),
            ("fsync", day.name),
            ("fsync", "incoming"),
        ]
        # With all that belongs in them, also in what Python would still have held back.
        assert disk.written["payload.csv"] == CSV_UPLOAD
        assert disk.written["metadata.json"] == (day / upload / "metadata.json").read_bytes()
        # And so is what the index says: SQLite waits for the disk with every change.
        with receiver.database._connect() as db:
            assert db.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL

    run(_with(tmp_path, body))


@pytest.mark.parametrize("for_good", [False, True], ids=["once", "from then on"])
@pytest.mark.parametrize("restart", [False, True], ids=["running", "restarted"])
def test_an_upload_that_was_refused_can_be_sent_again(tmp_path, disk, for_good, restart):
    def attempt(step):
        home = tmp_path / str(step)
        token = None

        async def first(receiver):
            nonlocal token
            token = await _node(receiver)
            await _send(receiver, token, STREAM_UPLOAD, "zero")
            with disk.failing(step, for_good=for_good):
                try:
                    stored = await _send(receiver, token)
                except IngestRejected as refused:
                    assert (refused.status, refused.code) == (500, "storage_error")
                    stored = None
            assert stored is not None or disk.was_reached
            if not restart:
                await again(receiver)

        async def again(receiver):
            assert (await _send(receiver, token)).status in {"accepted", "duplicate"}
            result = await _send(receiver, token)
            assert result.status == "duplicate"
            await receiver.purge_expired()
            _agree(receiver, [result.upload_id, *(await _zero(receiver))])
            assert (await receiver.status())["quarantined"] == 0

        async def _zero(receiver):
            return [(await _send(receiver, token, STREAM_UPLOAD, "zero")).upload_id]

        run(_with(home, first))
        if restart:
            run(_with(home, again))

    _each_step(disk, attempt, for_good=for_good)


def test_a_note_is_on_the_disk_before_anybody_hears_that_it_is_kept(tmp_path, disk):
    async def body(receiver):
        await _send(receiver, await _node(receiver))
        [upload] = _entries(receiver)
        disk.to_the_disk.clear()
        await receiver.annotate(1, note="n", review_status="new", map_excluded=False)
        (_, file), folder = disk.to_the_disk
        assert file.startswith(f".{notes.FILE}.tmp-") and folder == ("fsync", upload)
        [path] = receiver._archive.root.glob(f"incoming/*/{upload}/{notes.FILE}")
        assert disk.written[file] == path.read_bytes()

    run(_with(tmp_path, body))


@pytest.mark.parametrize("for_good", [False, True], ids=["once", "from then on"])
def test_a_note_is_kept_in_both_places_or_in_none(tmp_path, disk, for_good):
    """What people wrote stands in a file beside the upload and in the index."""

    def attempt(step):
        home = tmp_path / str(step)

        def of(receiver):
            [upload] = _entries(receiver)
            row = receiver.database.get_observation_sync(1)
            [folder] = receiver._archive.root.glob(f"incoming/*/{upload}")
            return row["note"], [item.note for item in notes.read(folder)]

        async def first(receiver):
            token = await _node(receiver)
            [upload] = [(await _send(receiver, token)).upload_id]
            words = {"review_status": "new", "map_excluded": False}
            await receiver.annotate(1, note="before", **words)
            with disk.failing(step, for_good=for_good):
                try:
                    is_kept = await receiver.annotate(1, note="after", **words)
                except StateError:
                    is_kept = False
            note, filed = of(receiver)
            assert note == ("after" if is_kept else "before")
            # Where the disk fails for good, the file may be ahead of the index.
            assert filed == [note] or (for_good and filed == ["after"])
            if not for_good:
                _agree(receiver, [upload])
            return note

        async def again(receiver):
            note, filed = of(receiver)
            _agree(receiver, _entries(receiver))
            return [note] == filed and note

        said = run(_with(home, first))
        assert run(_with(home, again)) in ({said, "after"} if for_good else {said})

    _each_step(disk, attempt, for_good=for_good)


@pytest.mark.parametrize("for_good", [False, True], ids=["once", "from then on"])
def test_an_upload_that_the_index_refused_can_be_sent_again(tmp_path, disk, monkeypatch, for_good):
    """The index fails, and then the disk while the upload is taken back."""

    def attempt(step):
        async def body(receiver):
            token = await _node(receiver)
            stores = WardriveDatabase.ingest_upload_sync

            def fails(self, *args, **kwargs):
                disk.failing_now = disk.failing(step, for_good=for_good)
                disk.failing_now.__enter__()
                raise OSError(28, "No space left on device")

            with monkeypatch.context() as patch:
                patch.setattr(WardriveDatabase, "ingest_upload_sync", fails)
                with pytest.raises(IngestRejected, match="storage_error"):
                    await _send(receiver, token)
            disk.failing_now.__exit__(None, None, None)
            assert WardriveDatabase.ingest_upload_sync is stores
            result = await _send(receiver, token)
            assert result.status == "accepted"
            await receiver.purge_expired()
            _agree(receiver, [result.upload_id])

        run(_with(tmp_path / str(step), body))

    _each_step(disk, attempt, for_good=for_good)


@pytest.mark.parametrize("for_good", [False, True], ids=["once", "from then on"])
@pytest.mark.parametrize("by", ["the operator", "retention"])
def test_what_was_to_be_deleted_goes_when_it_is_asked_again(tmp_path, disk, for_good, by):
    def attempt(step):
        async def body(receiver):
            token = await _node(receiver)
            stays = (await _send(receiver, token, STREAM_UPLOAD, "zero")).upload_id
            goes = (await _send(receiver, token)).upload_id
            with receiver.database._connect() as db:
                db.execute(
                    "UPDATE uploads SET received_at='2020-01-01T00:00:00+00:00' WHERE upload_id=?",
                    (goes,),
                )

            async def delete() -> bool:
                if by == "retention":
                    return (await receiver.purge_expired())["complete"]
                try:
                    return await receiver.delete_upload(goes)
                except AdminError as err:
                    assert err.code == "archive_not_removed"
                    return False

            with disk.failing(step, for_good=for_good):
                is_done = await delete()
            assert is_done != disk.was_reached
            if is_done:
                assert goes not in receiver.database.upload_ids_sync()
            else:
                await delete()
            # Nowhere in the archive, the work folder included.
            assert not list(receiver._archive.root.rglob(f"*{goes}*"))
            _agree(receiver, [stays])

        run(_with(tmp_path / str(step), body))

    _each_step(disk, attempt, for_good=for_good)


@pytest.mark.parametrize("for_good", [False, True], ids=["once", "from then on"])
def test_the_receiver_starts_whatever_it_cannot_set_aside(tmp_path, disk, for_good):
    def attempt(step):
        home = tmp_path / str(step)
        kept = None

        async def damage(receiver):
            nonlocal kept
            token = await _node(receiver)
            kept = (await _send(receiver, token)).upload_id
            day = next((receiver._archive.root / "incoming").iterdir())
            (day / "notes.txt").write_text("left by hand")
            (receiver._archive.root / "staging" / "half").mkdir()

        async def look(receiver):
            assert receiver.database.upload_ids_sync() == {kept}

        async def end(receiver):
            (aside,) = (receiver._archive.root / "quarantine").glob("*/entry")
            assert aside.read_text() == "left by hand"
            assert '"unexpected_entry"' in (aside.parent / "quarantine.json").read_text()
            # An attempt that could not even be tidied up has left a note without it.
            assert (await receiver.status())["quarantined"] in {1, 1 + for_good}
            _agree(receiver, [kept])

        run(_with(home, damage))
        receiver = Receiver(make_config(home))

        async def start():
            try:
                await receiver.start()
            except OSError:
                return  # not even its folders can be made
            await look(receiver)
            await receiver.stop()

        with disk.failing(step, for_good=for_good):
            run(start())
        run(_with(home, end))

    _each_step(disk, attempt, for_good=for_good)


def test_another_file_under_the_key_of_a_failed_one_does_not_replace_it_unseen(tmp_path):
    """The start could not index it, so its sender may have been told that it was stored."""

    async def body(receiver):
        token = await _node(receiver)
        first = await _send(receiver, token)
        with receiver.database._connect() as db:
            db.execute("DELETE FROM uploads")
        second = await _send(receiver, token, STREAM_UPLOAD)
        assert (second.status, second.upload_id) == ("accepted", first.upload_id)
        await receiver.purge_expired()
        _agree(receiver, [first.upload_id])
        (kept,) = (receiver._archive.root / "quarantine").glob("*/entry/payload.*")
        assert kept.read_bytes() == CSV_UPLOAD
        assert '"replaced"' in (kept.parents[1] / "quarantine.json").read_text()

    run(_with(tmp_path, body))


def test_a_leftover_of_another_day_is_found(tmp_path):
    async def body(receiver):
        token = await _node(receiver)
        first = await _send(receiver, token)
        with receiver.database._connect() as db:
            db.execute("DELETE FROM uploads")
        today = next((receiver._archive.root / "incoming").iterdir())
        today.rename(today.with_name("2026-10-12"))
        assert (await _send(receiver, token)).status == "accepted"
        _agree(receiver, [first.upload_id])
        assert (await receiver.status())["quarantined"] == 0

    run(_with(tmp_path, body))


def _with_many_rows(rows: int) -> bytes:
    lines = (f"02:00:00:00:{n >> 8:02x}:{n & 255:02x},Example {n}" for n in range(rows))
    return "\n".join(["MAC,SSID", *lines]).encode()


@pytest.mark.parametrize("by", ["the operator", "retention"])
def test_an_upload_is_stored_while_a_large_one_is_being_deleted(tmp_path, monkeypatch, by):
    """Every step gives the turn away, and an upload that is half deleted is found again."""
    monkeypatch.setattr(receiver_module, "DELETE_SECONDS", 0)  # one block for each step

    async def body(receiver):
        token = await _node(receiver)
        large = (await _send(receiver, token, _with_many_rows(1000))).upload_id
        with receiver.database._connect() as db:
            db.execute("UPDATE uploads SET received_at='2020-01-01T00:00:00+00:00'")
        seen = []
        deletes = WardriveDatabase.delete_rows_sync

        def counted(self, upload_id, until, **more):
            is_done = deletes(self, upload_id, until, **more)
            seen.append(self.stats_sync()["observations"])
            return is_done

        monkeypatch.setattr(WardriveDatabase, "delete_rows_sync", counted)
        work = receiver.purge_expired() if by == "retention" else receiver.delete_upload(large)
        deletion = asyncio.create_task(work)
        while not seen:
            await asyncio.sleep(0)
        other = await _send(receiver, token, STREAM_UPLOAD, "two")
        assert not deletion.done()
        await deletion
        assert seen[0] == 750 and seen[-1] == 1 and len(seen) >= 4
        _agree(receiver, [other.upload_id])
        audited = receiver.database.audit_log_sync()["items"]
        assert [item["target_id"] for item in audited if "record_count" in item["details"]] == [
            large
        ]

    run(_with(tmp_path, body))


def test_what_is_missing_is_said_and_taken_back_when_it_is_there_again(tmp_path):
    def status(receiver):
        (upload,) = receiver.database.list_uploads_sync()["items"]
        return upload["integrity_status"], receiver.database.stats_sync()["integrity_warnings"]

    async def body(receiver):
        token = await _node(receiver)
        upload_id = (await _send(receiver, token)).upload_id
        day = next((receiver._archive.root / "incoming").iterdir())
        away = tmp_path / "away"
        day.rename(away)
        assert (await receiver.reindex())["missing"] == 1
        assert status(receiver) == ("archive_missing", 1)
        # Back, and in the folder of another day.
        other_day = day.with_name("2026-10-12")
        away.rename(other_day)
        assert (await receiver.reindex())["missing"] == 0
        assert status(receiver) == ("verified", 0)
        assert (await receiver.original(upload_id)).path.parent.parent == other_day
        # Another file in its place is not the one that is missed.
        other_day.rename(away)
        await receiver.reindex()
        payload = away / upload_id / "payload.csv"
        payload.write_bytes(payload.read_bytes() + b"\n")
        away.rename(day)
        await receiver.reindex()
        assert status(receiver) == ("hash_mismatch", 1)

    run(_with(tmp_path, body))


def test_a_second_copy_of_an_upload_is_set_aside(tmp_path):
    async def body(receiver):
        token = await _node(receiver)
        upload_id = (await _send(receiver, token)).upload_id
        day = next((receiver._archive.root / "incoming").iterdir())
        for name in ("2020-01-01", "2030-01-01"):
            shutil.copytree(day, day.with_name(name))
        assert (await receiver.reindex())["quarantined"] == 2
        assert (await receiver.original(upload_id)).path.parent.parent == day
        await receiver.purge_expired()
        _agree(receiver, [upload_id])

    run(_with(tmp_path, body))


def test_after_a_reindex_every_file_is_compared_with_its_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver_module, "CHECK_SECONDS", 0)  # one file for each step

    async def body(receiver):
        token = await _node(receiver)
        uploads = [(await _send(receiver, token, key=str(number))).upload_id for number in range(4)]
        changed, gone = uploads[0], uploads[1]
        path = (await receiver.original(changed)).path
        path.write_bytes(path.read_bytes().replace(b"test-network", b"text-network"))
        shutil.rmtree((await receiver.original(gone)).path.parent)
        await receiver.reindex(actor="somebody")
        check = receiver._checking
        await receiver.reindex()
        assert receiver._checking is check, "one check at a time"
        await check
        found = {
            item["upload_id"]: item["integrity_status"]
            for item in receiver.database.list_uploads_sync()["items"]
        }
        assert found == {
            changed: "hash_mismatch",
            gone: "archive_missing",
            uploads[2]: "verified",
            uploads[3]: "verified",
        }
        (row,) = (
            item
            for item in receiver.database.audit_log_sync()["items"]
            if item["action"] == "archive_checked"
        )
        assert row["details"] == {
            "verified": 2,
            "mismatched": 1,
            "missing": 1,
            "actor": "somebody",
        }

    run(_with(tmp_path, body))


def test_the_check_goes_on_where_it_stopped(tmp_path):
    database = WardriveDatabase(tmp_path / "index.sqlite3")
    database.initialize_sync()
    store = archive_module.ArchiveStore(tmp_path / "archive")
    store.prepare_sync()
    now = datetime.now(UTC)
    for letter in "bdac":
        metadata = {"submission_id": letter * 32, "format": "csv"}
        relative, _ = store.write_sync(letter * 32, now, "csv", CSV_UPLOAD, metadata)
        database.ingest_upload_sync(CSV_UPLOAD, metadata, relative)
    steps = []
    after = ""
    while after is not None:
        step = database.check_archive_sync(store.root, after, 0)
        after = step["next"]
        steps.append((step["verified"], after and after[0]))
    assert steps == [(1, "a"), (1, "b"), (1, "c"), (1, None)]
