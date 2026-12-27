"""What was deleted or replaced goes from the disk, also when somebody was reading (ADR-0040).

SQLite puts its write-ahead log into the file when the last connection closes, unless
that one only reads. So whoever writes has to see to it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest

pytest.importorskip("aiohttp")
from service_helpers import CSV_UPLOAD, make_config, run

from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service.receiver import Receiver

UPLOAD = "a" * 32
SECONDS = 10


def _drive(name: str = "Example", rows: int = 40) -> bytes:
    lines = [f"02:00:00:00:00:{n:02X},{name} {n},WIFI" for n in range(rows)]
    return "\n".join(["MAC,SSID,Type", *lines]).encode()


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
    database.ingest_upload_sync(_drive(), _about(), "incoming/x/a")
    return database


def _on_disk(db: WardriveDatabase, text: str) -> int:
    """How often it is in the index, or in what has not been put into it yet."""
    files = db.path.parent.glob(f"{db.path.name}*")
    return sum(len(re.findall(text.encode(), path.read_bytes())) for path in files)


@contextmanager
def _somebody_reads(db: WardriveDatabase) -> Iterator[None]:
    with db._read() as reading:
        yield
        reading.execute("SELECT COUNT(*) FROM observations").fetchone()


def _note(db: WardriveDatabase, text: str) -> None:
    db.update_observation_sync(
        1, note=text, review_status="new", map_excluded=False, folder_of=lambda _place: None
    )


CHANGES = {
    "a note": lambda db: _note(db, ""),
    "a deletion": lambda db: db.delete_upload_sync(UPLOAD),
    "an upload": lambda db: db.ingest_upload_sync(_drive("More"), _about("b" * 32), "x"),
    "an entry in the log": lambda db: db.audit_action_sync("made_up", "service", "x", {}),
}


@pytest.mark.parametrize("name", CHANGES)
def test_a_change_leaves_nothing_behind_or_says_so(db, name):
    _note(db, "Old words")
    log = db.path.with_name(f"{db.path.name}-wal")
    with _somebody_reads(db):
        CHANGES[name](db)
        assert db.log_is_left
        assert not db.empty_log_sync(0.01)
        assert log.stat().st_size
    assert log.stat().st_size, "nobody but a writer can do it"
    assert db.empty_log_sync()
    assert not db.log_is_left
    assert not log.exists() or not log.stat().st_size
    assert _on_disk(db, "Old words") == (name in {"an upload", "an entry in the log"})
    # Nobody reads: it is done at once.
    db.audit_action_sync("made_up", "service", "x", {})
    assert not db.log_is_left


def test_a_deleted_upload_is_gone_at_once_while_nobody_asks_anything(db):
    assert _on_disk(db, r"Example \d")
    # Has read before and is still open, so that the one that deletes is not the last to close.
    reader = sqlite3.connect(f"{db.path.as_uri()}?mode=ro", uri=True)
    try:
        assert reader.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 40
        assert db.delete_upload_sync(UPLOAD)
        assert _on_disk(db, r"Example \d") == 0
    finally:
        reader.close()


def test_a_deletion_stands_when_the_disk_is_too_full_to_tidy_up(db, monkeypatch, caplog):
    class Full(sqlite3.Connection):
        def execute(self, sql, *args):
            if "wal_checkpoint" in sql:
                raise sqlite3.OperationalError("database or disk is full")
            return super().execute(sql, *args)

    with monkeypatch.context() as full:
        full.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=Full))
        assert db.delete_upload_sync(UPLOAD)
        assert not db.empty_log_sync()
    assert "OperationalError" in caplog.text
    assert "Example" not in caplog.text
    assert not db.upload_exists_sync(UPLOAD)
    assert db.empty_log_sync()
    assert _on_disk(db, r"Example \d") == 0


def test_an_index_that_cannot_be_opened_is_tried_again(db, monkeypatch):
    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    db.log_is_left = True
    with monkeypatch.context() as gone:
        gone.setattr(sqlite3, "connect", fail)
        assert not db.empty_log_sync()
    assert db.empty_log_sync()


# -- the service ---------------------------------------------------------------------


class _Reading:
    """A question that takes as long as it is told to, on a thread for reading."""

    def __init__(self, receiver: Receiver) -> None:
        self._began, self.go_on = threading.Event(), threading.Event()
        self._task = asyncio.create_task(receiver.read(self._read, db=receiver.database))

    def _read(self, db: WardriveDatabase) -> None:
        with _somebody_reads(db):
            self._began.set()
            self.go_on.wait(SECONDS)

    async def __aenter__(self) -> _Reading:
        await asyncio.to_thread(self._began.wait, SECONDS)
        return self

    async def __aexit__(self, *_error) -> None:
        self.go_on.set()
        await self._task


def _with_an_upload(tmp_path, body):
    async def scenario():
        receiver = Receiver(make_config(tmp_path))
        await receiver.start()
        try:
            _, token = await receiver.add_source("Node North")
            await _send(receiver, token, _drive())
            return await asyncio.wait_for(body(receiver, token), 3 * SECONDS)
        finally:
            await receiver.stop()

    return run(scenario())


async def _send(receiver: Receiver, token: str, payload: bytes) -> str:
    accepted = await receiver.accept(
        token=token,
        source=receiver.authenticate(token),
        payload=payload,
        content_type="text/csv",
        idempotency_key=None,
    )
    return accepted.upload_id


async def _until_gone(db: WardriveDatabase) -> None:
    async with asyncio.timeout(SECONDS):
        while _on_disk(db, r"Example \d"):
            await asyncio.sleep(0.02)


def test_the_answer_to_a_deletion_waits_for_those_who_read(tmp_path):
    async def body(receiver, _token):
        (upload,) = receiver.database.upload_ids_sync()
        async with _Reading(receiver) as question:
            asyncio.get_running_loop().call_later(0.4, question.go_on.set)
            assert await receiver.delete_upload(upload)
            assert question.go_on.is_set()
            assert _on_disk(receiver.database, r"Example \d") == 0

    _with_an_upload(tmp_path, body)


@pytest.mark.parametrize("by", ["an operator", "retention"])
def test_a_deletion_is_finished_when_a_long_question_ends(tmp_path, monkeypatch, caplog, by):
    """Without anything else that writes. Until then it holds up nobody."""
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(receiver_module, "ERASE_WAIT", 0.3)

    async def body(receiver, token):
        db = receiver.database
        (upload,) = db.upload_ids_sync()
        async with _Reading(receiver):
            began = time.monotonic()
            if by == "retention":
                later = datetime.now(UTC) + timedelta(days=400)
                ran = await receiver.purge_expired(later)
                assert (ran["uploads_purged"], ran["complete"]) == (1, True)
            else:
                assert await receiver.delete_upload(upload)
            assert time.monotonic() - began < SECONDS / 2
            assert not db.upload_exists_sync(upload)
            assert _on_disk(db, r"Example \d")
            # An upload is taken meanwhile, and a note.
            await asyncio.wait_for(_send(receiver, token, CSV_UPLOAD), SECONDS / 2)
        await _until_gone(db)
        while "is overwritten on the disk now" not in caplog.text:
            await asyncio.sleep(0.02)
        assert caplog.text.count("somebody has been reading the index for long") == 1

    _with_an_upload(tmp_path, body)


def test_a_deletion_is_finished_before_the_service_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver_module, "ERASE_WAIT", 0.1)
    databases = []

    async def body(receiver, _token):
        databases.append(receiver.database)
        (upload,) = receiver.database.upload_ids_sync()
        question = _Reading(receiver)
        await question.__aenter__()
        assert await receiver.delete_upload(upload)
        # The service stops while the question is being answered, and gives up on every
        # other try before that.
        asyncio.get_running_loop().call_later(1.3, question.go_on.set)

    _with_an_upload(tmp_path, body)
    assert _on_disk(databases[0], r"Example \d") == 0


def test_a_deletion_that_waits_for_readers_stores_an_upload_meanwhile(tmp_path):
    async def body(receiver, token):
        (upload,) = receiver.database.upload_ids_sync()
        async with _Reading(receiver):
            deleting = asyncio.create_task(receiver.delete_upload(upload))
            while receiver.database.upload_exists_sync(upload):
                await asyncio.sleep(0.01)
            began = time.monotonic()
            await _send(receiver, token, CSV_UPLOAD)
            assert not deleting.done()
            assert time.monotonic() - began < receiver_module.ERASE_WAIT
        assert await deleting
        assert _on_disk(receiver.database, r"Example \d") == 0

    _with_an_upload(tmp_path, body)


def test_the_bridge_waits_for_a_deletion_longer_than_the_receiver_does():
    receiver_admin = pytest.importorskip("biscuit_bridge.receiver_admin")
    assert receiver_admin._DELETE_TIMEOUT_SECONDS > 2 * receiver_module.ERASE_WAIT
