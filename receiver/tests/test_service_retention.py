"""Retention and quarantine: what is deleted, when, and what is set aside instead.

Retention is a standing obligation, not a convenience, so these tests check the
awkward cases as well as the plain one: a run interrupted half-way, a restart
in between, a receipt time in a form the comparison would misread, an archive
that can never be indexed, and data that must be gone from the database file
itself and not only from query results.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import (  # noqa: E402
    CSV_UPLOAD,
    STREAM_UPLOAD,
    cleanup,
    make_config,
    run,
    short_directory,
)

from wardrive_receiver.database import WardriveDatabase  # noqa: E402
from wardrive_receiver.service import archive as archive_module  # noqa: E402
from wardrive_receiver.service import cli  # noqa: E402
from wardrive_receiver.service import receiver as receiver_module  # noqa: E402
from wardrive_receiver.service import server as server_module  # noqa: E402
from wardrive_receiver.service.admin import build_admin_app  # noqa: E402
from wardrive_receiver.service.archive import (  # noqa: E402
    _MAX_METADATA_BYTES,
    ArchiveStore,
    inspect_upload,
)
from wardrive_receiver.service.receiver import IngestRejected, Receiver  # noqa: E402
from wardrive_receiver.service.server import Service  # noqa: E402
from wardrive_receiver.service.settings import (  # noqa: E402
    AdminConfig,
    ConfigError,
    from_mapping,
)

TLS = {"tls_cert": "/ssl/fullchain.pem", "tls_key": "/ssl/privkey.pem"}
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _configured(tmp_path, *, retention_days=14, quarantine_days=14):
    config = make_config(tmp_path)
    storage = replace(
        config.storage, retention_days=retention_days, quarantine_days=quarantine_days
    )
    return replace(config, storage=storage)


async def _started(config):
    receiver = Receiver(config)
    await receiver.start()
    return receiver


async def _node(receiver):
    _, token = await receiver.add_source("Node North")
    return token, receiver.authenticate(token)


async def _upload(receiver, node, payload=CSV_UPLOAD, key=None, content_type="text/csv"):
    token, source = node
    result = await receiver.accept(
        token=token,
        source=source,
        payload=payload,
        content_type=content_type,
        idempotency_key=key,
    )
    return result.upload_id


def _set_received(receiver, upload_id, value):
    """Give an indexed upload the receipt time ``value`` (a datetime or raw text)."""
    text = value.isoformat() if isinstance(value, datetime) else value
    connection = sqlite3.connect(receiver.database.path)
    with connection:
        connection.execute("UPDATE uploads SET received_at=? WHERE upload_id=?", (text, upload_id))
    connection.close()


def _rows(receiver, sql, *parameters):
    connection = sqlite3.connect(receiver.database.path)
    try:
        return connection.execute(sql, parameters).fetchall()
    finally:
        connection.close()


def _archived(receiver):
    root = receiver.config.storage.data_dir / "archive" / "incoming"
    return sorted(entry.name for day in root.iterdir() for entry in day.iterdir())


def _quarantined(receiver_or_root):
    root = getattr(receiver_or_root, "config", None)
    base = (
        receiver_or_root.config.storage.data_dir / "archive"
        if root is not None
        else receiver_or_root
    )
    found = {}
    for entry in sorted((base / "quarantine").iterdir()):
        found[entry.name] = json.loads((entry / "quarantine.json").read_text())["reason"]
    return found


# -- settings ---------------------------------------------------------------------


def test_retention_defaults_and_bounds():
    storage = from_mapping({"ingest": TLS}).storage
    assert (storage.retention_days, storage.quarantine_days) == (14, 14)
    configured = from_mapping(
        {"ingest": TLS, "storage": {"retention_days": 1, "quarantine_days": 365}}
    ).storage
    assert (configured.retention_days, configured.quarantine_days) == (1, 365)
    for key in ("retention_days", "quarantine_days"):
        # Zero would mean "keep nothing" or "keep for ever", depending on who
        # reads it. Neither is accepted; nor is a period given as text.
        for bad in (0, -1, 366, True, "14", 1.5):
            with pytest.raises(ConfigError, match=key):
                from_mapping({"ingest": TLS, "storage": {key: bad}})


# -- the archive store ------------------------------------------------------------


def _store(tmp_path):
    archive = ArchiveStore(tmp_path / "archive")
    archive.prepare_sync()
    return archive


def _write(archive, upload_id="a" * 32, payload=b"MAC,SSID\n", when=NOW):
    return archive.write_sync(upload_id, when, "csv", payload, {"submission_id": upload_id})


def _set_aside(archive):
    found = archive.invalid_sync()
    for entry, reason in found:
        archive.quarantine_sync(entry, reason, NOW)
    return [reason for _, reason in found]


def test_removal_reports_what_it_freed_and_tolerates_absence(tmp_path):
    archive = _store(tmp_path)
    relative, written = _write(archive)
    assert archive.remove_sync(relative) == written
    assert archive.remove_sync(relative) == 0
    assert archive.size_bytes_sync() == 0
    # Nothing half-removed is left where the next start would look.
    assert list((tmp_path / "archive" / "staging").iterdir()) == []


def test_removal_only_ever_takes_one_upload(tmp_path):
    archive = _store(tmp_path)
    relative, _ = _write(archive)
    day = relative.rsplit("/", 1)[0]
    # A stored path naming the whole day, or reaching inside an upload, is not
    # an upload and is refused.
    for not_an_upload in (day, f"{relative}/payload.csv", "incoming", "quarantine", "."):
        with pytest.raises(ValueError, match="not an archived upload"):
            archive.remove_sync(not_an_upload)
    assert (tmp_path / "archive" / relative / "payload.csv").exists()


def _damage(tmp_path, kind):
    archive = _store(tmp_path)
    relative, _ = _write(archive)
    upload = tmp_path / "archive" / relative
    day = upload.parent
    target = upload
    if kind == "metadata_missing":
        (upload / "metadata.json").unlink()
    elif kind == "metadata_torn":
        (upload / "metadata.json").write_text('{"submission_id": "aaaa')
    elif kind == "metadata_not_an_object":
        (upload / "metadata.json").write_text('["a"]')
    elif kind == "metadata_not_text":
        (upload / "metadata.json").write_bytes(b"\xff\xfe\x00")
    elif kind == "metadata_huge":
        # Well-formed and carrying the right id: only its size is wrong.
        (upload / "metadata.json").write_text(
            json.dumps({"submission_id": "a" * 32, "padding": "x" * _MAX_METADATA_BYTES})
        )
    elif kind == "metadata_is_a_link":
        (upload / "metadata.json").unlink()
        secret = tmp_path / "elsewhere.json"
        secret.write_text(json.dumps({"submission_id": "a" * 32}))
        (upload / "metadata.json").symlink_to(secret)
    elif kind == "other_id":
        (upload / "metadata.json").write_text(json.dumps({"submission_id": "b" * 32}))
    elif kind == "payload_missing":
        (upload / "payload.csv").unlink()
    elif kind == "payload_twice":
        (upload / "payload.json").write_text("[]")
    elif kind == "stray_file":
        target = day / "notes.txt"
        target.write_text("left here by hand")
    elif kind == "odd_name":
        target = day / ("A" * 32)
        upload.rename(target)
    elif kind == "link":
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "precious.txt").write_text("not ours")
        target = day / ("c" * 32)
        target.symlink_to(outside, target_is_directory=True)
    return archive, target


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("metadata_missing", "unreadable_metadata"),
        ("metadata_torn", "unreadable_metadata"),
        ("metadata_not_an_object", "unreadable_metadata"),
        ("metadata_not_text", "unreadable_metadata"),
        ("metadata_huge", "unreadable_metadata"),
        ("metadata_is_a_link", "unreadable_metadata"),
        ("other_id", "id_mismatch"),
        ("payload_missing", "payload_missing"),
        ("payload_twice", "payload_ambiguous"),
        ("stray_file", "unexpected_entry"),
        ("odd_name", "unexpected_entry"),
        ("link", "unexpected_entry"),
    ],
)
def test_every_kind_of_damage_is_recognised_and_set_aside(tmp_path, kind, reason):
    archive, target = _damage(tmp_path, kind)
    assert inspect_upload(target) == reason
    intact_relative, _ = _write(archive, "d" * 32)
    assert inspect_upload(tmp_path / "archive" / intact_relative) is None

    assert _set_aside(archive) == [reason]
    assert not os.path.lexists(target)
    # Set aside, not deleted: the entry is in quarantine with the reason.
    (name,) = _quarantined(tmp_path / "archive")
    assert name.startswith("20261214T120000Z-")
    assert _quarantined(tmp_path / "archive")[name] == reason
    assert os.path.lexists(tmp_path / "archive" / "quarantine" / name / "entry")
    # The intact upload is untouched, and a second pass finds nothing to do.
    assert (tmp_path / "archive" / intact_relative / "payload.csv").exists()
    assert _set_aside(archive) == []
    # Nothing recovery globs for is left that it could not index.
    assert all(
        inspect_upload(path.parent) is None
        for path in (tmp_path / "archive").glob("incoming/*/*/metadata.json")
    )


def test_a_planted_link_is_moved_as_a_link_and_its_target_left_alone(tmp_path):
    archive, _ = _damage(tmp_path, "link")
    assert _set_aside(archive) == ["unexpected_entry"]
    assert (tmp_path / "outside" / "precious.txt").read_text() == "not ours"
    (name,) = _quarantined(tmp_path / "archive")
    assert (tmp_path / "archive" / "quarantine" / name / "entry").is_symlink()
    # Expiry removes the link, never what it points to.
    assert archive.expire_quarantine_sync(NOW + timedelta(seconds=1)) == (1, 0)
    assert (tmp_path / "outside" / "precious.txt").read_text() == "not ours"


def test_quarantine_refuses_anything_that_is_not_an_archive_entry(tmp_path):
    archive = _store(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    relative, _ = _write(archive)
    for not_an_entry in (
        outside,
        tmp_path / "archive" / "incoming",
        tmp_path / "archive" / relative.rsplit("/", 1)[0],
        tmp_path / "archive" / relative / "payload.csv",
    ):
        with pytest.raises(ValueError, match="not an archive entry"):
            archive.quarantine_sync(not_an_entry, "test", NOW)
    assert outside.exists() and (tmp_path / "archive" / relative / "payload.csv").exists()


def test_two_entries_quarantined_in_the_same_second_do_not_collide(tmp_path):
    archive = _store(tmp_path)
    first, _ = _write(archive, "a" * 32, when=NOW)
    second, _ = _write(archive, "a" * 32, when=NOW - timedelta(days=1))
    archive.quarantine_sync(tmp_path / "archive" / first, "test", NOW)
    archive.quarantine_sync(tmp_path / "archive" / second, "test", NOW)
    assert len(_quarantined(tmp_path / "archive")) == 2
    assert archive.quarantine_summary_sync()[0] == 2
    assert archive.quarantine_summary_sync()[1] > 0


def test_quarantine_expires_by_when_it_was_set_aside(tmp_path):
    archive = _store(tmp_path)
    old, _ = _write(archive, "a" * 32)
    new, _ = _write(archive, "b" * 32)
    archive.quarantine_sync(tmp_path / "archive" / old, "test", NOW - timedelta(days=15))
    archive.quarantine_sync(tmp_path / "archive" / new, "test", NOW - timedelta(days=13))
    # Something this service did not name: judged by when it appeared.
    stray = tmp_path / "archive" / "quarantine" / "left-by-hand"
    stray.write_text("x")
    ancient = (NOW - timedelta(days=400)).timestamp()
    os.utime(stray, (ancient, ancient))

    assert archive.expire_quarantine_sync(NOW - timedelta(days=14)) == (2, 0)
    (kept,) = _quarantined(tmp_path / "archive")
    assert kept.endswith("b" * 32)
    # Exactly at the boundary is not yet expired; one second past it is.
    assert archive.expire_quarantine_sync(NOW - timedelta(days=13)) == (0, 0)
    one_second_past = NOW - timedelta(days=13) + timedelta(seconds=1)
    assert archive.expire_quarantine_sync(one_second_past) == (1, 0)
    assert archive.quarantine_summary_sync() == (0, 0)


def _refuse_deleting(monkeypatch, fragment):
    """Make deleting any tree whose path contains ``fragment`` fail."""
    real = archive_module.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if fragment in str(path):
            if kwargs.get("ignore_errors"):
                return None  # as the real one would: fail, and say nothing
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(archive_module.shutil, "rmtree", rmtree)


def test_a_deletion_that_fails_is_reported_not_swallowed(tmp_path, monkeypatch):
    archive = _store(tmp_path)
    relative, _ = _write(archive)
    _refuse_deleting(monkeypatch, "removed-")
    with pytest.raises(PermissionError):
        archive.remove_sync(relative)
    # Even so it has left incoming/, so recovery cannot index it again, and
    # the next start clears what is left of it.
    assert not (tmp_path / "archive" / relative).exists()
    assert len(list((tmp_path / "archive" / "staging").iterdir())) == 1
    monkeypatch.undo()
    archive.prepare_sync()
    assert list((tmp_path / "archive" / "staging").iterdir()) == []


def test_one_quarantined_entry_that_will_not_go_does_not_shield_the_rest(tmp_path, monkeypatch):
    archive = _store(tmp_path)
    for letter in "abc":
        relative, _ = _write(archive, letter * 32)
        archive.quarantine_sync(tmp_path / "archive" / relative, "test", NOW)
    _refuse_deleting(monkeypatch, "b" * 32)
    assert archive.expire_quarantine_sync(NOW + timedelta(days=1)) == (2, 1)
    (left,) = _quarantined(tmp_path / "archive")
    assert left.endswith("b" * 32)
    monkeypatch.undo()
    assert archive.expire_quarantine_sync(NOW + timedelta(days=1)) == (1, 0)


def test_emptied_days_are_removed_but_never_today(tmp_path):
    archive = _store(tmp_path)
    today = datetime.now(UTC)
    old, _ = _write(archive, "a" * 32, when=today - timedelta(days=30))
    kept, _ = _write(archive, "b" * 32, when=today - timedelta(days=20))
    current, _ = _write(archive, "c" * 32, when=today)
    archive.remove_sync(old)
    archive.remove_sync(current)
    archive.prune_empty_days_sync()
    days = sorted(day.name for day in (tmp_path / "archive" / "incoming").iterdir())
    # The emptied old day is gone. Today's stays although it is empty: an
    # upload may be about to be renamed into it.
    assert days == sorted(
        [(today - timedelta(days=20)).strftime("%Y-%m-%d"), today.strftime("%Y-%m-%d")]
    )
    assert (tmp_path / "archive" / kept).exists()


# -- the index --------------------------------------------------------------------


def _database(tmp_path):
    database = WardriveDatabase(tmp_path / "wardrive.sqlite3")
    database.initialize_sync()
    return database


def _ingest(database, upload_id, received_at):
    metadata = {"submission_id": upload_id, "format": "csv", "content_type": "text/csv"}
    if received_at is not None:
        metadata["received_at"] = received_at
    database.ingest_upload_sync(CSV_UPLOAD, metadata, f"incoming/2026-12-01/{upload_id}")


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2026-12-01T10:00:00Z", "2026-12-01T10:00:00+00:00"),
        ("2026-12-01T10:00:00+00:00", "2026-12-01T10:00:00+00:00"),
        ("2026-12-01T12:30:00+02:30", "2026-12-01T10:00:00+00:00"),
        ("2026-12-01T05:00:00-05:00", "2026-12-01T10:00:00+00:00"),
        ("2026-12-01T10:00:00", "2026-12-01T10:00:00+00:00"),
        ("2026-12-01T10:00:00.250000Z", "2026-12-01T10:00:00.250000+00:00"),
        (" 2026-12-01T10:00:00Z ", "2026-12-01T10:00:00+00:00"),
    ],
)
def test_receipt_times_are_stored_in_one_form(tmp_path, given, stored):
    database = _database(tmp_path)
    _ingest(database, "a" * 32, given)
    assert database.get_upload_sync("a" * 32)["received_at"] == stored


def test_a_receipt_time_with_no_zone_is_utc_wherever_the_host_is(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    try:
        database = _database(tmp_path)
        _ingest(database, "a" * 32, "2026-12-01T10:00:00")
        assert database.get_upload_sync("a" * 32)["received_at"] == "2026-12-01T10:00:00+00:00"
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize(
    "given", [None, "", "yesterday", "9999-99-99", 17, "0001-01-01T00:00:00+14:00"]
)
def test_a_receipt_time_that_cannot_be_read_becomes_now_not_never(tmp_path, given):
    database = _database(tmp_path)
    before = datetime.now(UTC)
    _ingest(database, "a" * 32, given)
    stored = datetime.fromisoformat(database.get_upload_sync("a" * 32)["received_at"])
    assert before - timedelta(seconds=5) <= stored <= datetime.now(UTC)
    # So retention reaches it: not before its period, but certainly after.
    assert database.uploads_received_before_sync(before - timedelta(days=1)) == []
    assert len(database.uploads_received_before_sync(datetime.now(UTC) + timedelta(days=15))) == 1


def test_expired_uploads_are_found_oldest_first_whatever_their_precision(tmp_path):
    database = _database(tmp_path)
    _ingest(database, "c" * 32, "2026-12-01T10:00:01+00:00")
    _ingest(database, "b" * 32, "2026-12-01T10:00:00.500000+00:00")
    _ingest(database, "a" * 32, "2026-12-01T10:00:00+00:00")
    _ingest(database, "d" * 32, "2026-12-01T09:00:00-02:00")  # 11:00 UTC

    def before(moment, limit=100):
        return [row["upload_id"][0] for row in database.uploads_received_before_sync(moment, limit)]

    assert before(datetime(2026, 12, 2, tzinfo=UTC)) == ["a", "b", "c", "d"]
    assert before(datetime(2026, 12, 1, 10, 0, 0, 500000, tzinfo=UTC)) == ["a"]
    assert before(datetime(2026, 12, 1, 10, 0, 1, tzinfo=UTC)) == ["a", "b"]
    assert before(datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)) == []
    # The cutoff may be given in any zone; a time with no zone is refused,
    # because guessing one would move the boundary by hours.
    east = timezone(timedelta(hours=2))
    assert before(datetime(2026, 12, 1, 13, 0, tzinfo=east)) == ["a", "b", "c"]
    assert before(datetime(2026, 12, 1, 13, 0, 1, tzinfo=east)) == ["a", "b", "c", "d"]
    with pytest.raises(ValueError, match="timezone-aware"):
        database.uploads_received_before_sync(datetime(2026, 12, 2))
    assert before(datetime(2026, 12, 2, tzinfo=UTC), limit=2) == ["a", "b"]
    assert before(datetime(2026, 12, 2, tzinfo=UTC), limit=0) == ["a"]
    assert database.upload_ids_sync() == {letter * 32 for letter in "abcd"}


def test_receipt_times_written_by_an_older_version_are_rewritten(tmp_path):
    database = _database(tmp_path)
    for letter in "abcde":
        _ingest(database, letter * 32, "2026-12-01T10:00:00+00:00")
    legacy = {
        "a": "2026-12-01T10:00:00Z",
        "b": "2026-12-01T12:00:00+02:00",
        "c": "2026-12-01 10:00:00",
        "d": "not a time",
    }
    connection = sqlite3.connect(database.path)
    with connection:
        for letter, text in legacy.items():
            connection.execute(
                "UPDATE uploads SET received_at=? WHERE upload_id=?", (text, letter * 32)
            )
    connection.close()
    # Compared as text, "not a time" sorts after every date: never purged.
    far_future = datetime(2100, 1, 1, tzinfo=UTC)
    assert "d" * 32 not in {
        row["upload_id"] for row in database.uploads_received_before_sync(far_future)
    }

    assert database.canonicalise_receipt_times_sync() == 4
    assert database.canonicalise_receipt_times_sync() == 0
    for letter in "abce":
        assert database.get_upload_sync(letter * 32)["received_at"] == "2026-12-01T10:00:00+00:00"
    assert len(database.uploads_received_before_sync(far_future)) == 5


def test_deleted_observations_are_gone_from_the_database_file(tmp_path):
    database = _database(tmp_path)
    marker = b"zq-forensic-marker-91827"
    payload = CSV_UPLOAD.replace(b"test-network", marker)
    metadata = {"submission_id": "a" * 32, "format": "csv", "content_type": "text/csv"}
    database.ingest_upload_sync(payload, metadata, f"incoming/2026-12-01/{'a' * 32}")

    def on_disk():
        connection = sqlite3.connect(database.path)
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.close()
        return b"".join(
            path.read_bytes() for path in tmp_path.iterdir() if path.name.startswith("wardrive")
        )

    assert marker in on_disk()
    assert database.delete_upload_sync("a" * 32, action="retention_purge")
    # Not merely unlisted: overwritten. Without secure_delete the row would
    # still be readable in the file's free pages.
    assert marker not in on_disk()


def test_recovery_says_why_an_archive_was_not_indexed(tmp_path, monkeypatch):
    archive = _store(tmp_path)
    archive.write_sync("a" * 32, NOW, "csv", CSV_UPLOAD, {"submission_id": "a" * 32})
    poison, _ = archive.write_sync(
        "b" * 32, NOW, "json", b"\xff\xfe not json", {"submission_id": "b" * 32, "format": "json"}
    )
    unlucky, _ = archive.write_sync("c" * 32, NOW, "csv", CSV_UPLOAD, {"submission_id": "c" * 32})
    surprising, _ = archive.write_sync(
        "d" * 32, NOW, "csv", CSV_UPLOAD, {"submission_id": "d" * 32}
    )
    database = _database(tmp_path)
    real = WardriveDatabase.ingest_upload_sync

    def flaky(self, payload, metadata, relative, **kwargs):
        if metadata["submission_id"] == "c" * 32:
            raise sqlite3.OperationalError("database or disk is full")
        if metadata["submission_id"] == "d" * 32:
            # Not one of the errors anyone listed. It must not escape.
            raise OverflowError("Python int too large to convert to SQLite INTEGER")
        return real(self, payload, metadata, relative, **kwargs)

    monkeypatch.setattr(WardriveDatabase, "ingest_upload_sync", flaky)
    failures: dict[str, str] = {}
    result = database.restore_archive_sync(archive.root, failures=failures)
    assert (result["indexed"], result["failed"]) == (1, 3)
    assert failures == {poison: "content", unlucky: "storage", surprising: "content"}
    assert database.upload_ids_sync() == {"a" * 32}
    # The old call shape still works and still counts.
    assert database.restore_archive_sync(archive.root)["failed"] == 3


# -- the receiver: retention ------------------------------------------------------


def test_expired_uploads_are_deleted_from_the_index_and_the_archive(tmp_path):
    config = _configured(tmp_path, retention_days=14)

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)
            expired = await _upload(receiver, node, key="expired")
            boundary = await _upload(receiver, node, STREAM_UPLOAD, "boundary", "text/plain")
            fresh = await _upload(receiver, node, key="fresh")
            _set_received(receiver, expired, NOW - timedelta(days=14, seconds=1))
            # Exactly the retention period old: kept. One second more is not.
            _set_received(receiver, boundary, NOW - timedelta(days=14))
            _set_received(receiver, fresh, NOW - timedelta(days=13, hours=23))
            size_before = receiver._archive_bytes
            emptied_day = tmp_path / "data" / "archive" / "incoming" / "2020-01-01"
            emptied_day.mkdir()

            summary = await receiver.purge_expired(NOW)
            assert summary["uploads_purged"] == 1 and summary["complete"] is True
            assert summary["cutoff"] == "2026-11-30T12:00:00+00:00"
            # A day directory with nothing left in it goes too.
            assert not emptied_day.exists()
            assert _archived(receiver) == sorted([boundary, fresh])
            assert receiver.database.upload_ids_sync() == {boundary, fresh}
            # Every observation indexed from it went with it.
            assert _rows(receiver, "SELECT COUNT(*) FROM observations WHERE upload_id=?", expired)[
                0
            ] == (0,)
            assert _rows(receiver, "SELECT COUNT(*) FROM observations")[0][0] == 3
            # The quota counter follows the disk exactly.
            assert summary["bytes_freed"] == size_before - receiver._archive_bytes > 0
            assert receiver._archive_bytes == receiver._archive.size_bytes_sync()
            # Audited, with nothing in the audit row that the purge removed.
            ((action, target, details),) = _rows(
                receiver,
                "SELECT action,target_id,details_json FROM audit_log WHERE action=?",
                "retention_purge",
            )
            assert (action, target) == ("retention_purge", expired)
            assert set(json.loads(details)) == {"sha256", "record_count"}

            status = await receiver.status()
            assert status["retention_days"] == 14 and status["uploads"] == 2
            assert status["last_retention_run"] == summary

            # A second run has nothing to do and says so.
            again = await receiver.purge_expired(NOW)
            assert (again["uploads_purged"], again["bytes_freed"], again["complete"]) == (
                0,
                0,
                True,
            )
            # One second later the boundary upload has expired too.
            later = await receiver.purge_expired(NOW + timedelta(seconds=1))
            assert later["uploads_purged"] == 1 and _archived(receiver) == [fresh]
        finally:
            await receiver.stop()

    run(scenario())


def test_a_purged_upload_stays_purged_across_a_restart(tmp_path):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        node = await _node(receiver)
        expired = await _upload(receiver, node, key="k")
        _set_received(receiver, expired, NOW - timedelta(days=30))
        await receiver.purge_expired(NOW)
        await receiver.stop()

        restarted = await _started(config)
        try:
            assert restarted.database.upload_ids_sync() == set()
            assert _archived(restarted) == [] and restarted._archive_bytes == 0
            # The idempotency key was remembered exactly as long as the upload:
            # the same key now stores a new upload instead of answering "duplicate".
            token = None
            for source in restarted.list_sources():
                token = await restarted.rotate_source(source["source_id"])
            node_again = (token, restarted.authenticate(token))
            result = await restarted.accept(
                token=token,
                source=node_again[1],
                payload=CSV_UPLOAD,
                content_type="text/csv",
                idempotency_key="k",
            )
            assert result.status == "accepted" and result.upload_id == expired
        finally:
            await restarted.stop()

    run(scenario())


def test_an_interrupted_purge_never_brings_an_upload_back(tmp_path, monkeypatch):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        node = await _node(receiver)
        expired = await _upload(receiver, node)
        _set_received(receiver, expired, NOW - timedelta(days=30))

        real = WardriveDatabase.delete_upload_sync
        monkeypatch.setattr(
            WardriveDatabase,
            "delete_upload_sync",
            lambda self, upload_id, action="x": (_ for _ in ()).throw(
                sqlite3.OperationalError("database is locked")
            ),
        )
        summary = await receiver.purge_expired(NOW)
        # Reported as unfinished, not as a clean run.
        assert summary["complete"] is False and summary["uploads_purged"] == 0
        # The archive went first, so what is left is a row without an archive.
        assert _archived(receiver) == [] and receiver._archive_bytes == 0
        assert receiver.database.upload_ids_sync() == {expired}
        await receiver.stop()

        # A restart in that state must not index the upload again (there is
        # nothing to index) and the next run finishes the job.
        monkeypatch.setattr(WardriveDatabase, "delete_upload_sync", real)
        restarted = await _started(config)
        try:
            assert restarted.database.upload_ids_sync() == {expired}
            summary = await restarted.purge_expired(NOW)
            assert summary["complete"] is True and summary["uploads_purged"] == 1
            assert summary["bytes_freed"] == 0
            assert restarted.database.upload_ids_sync() == set()
        finally:
            await restarted.stop()

    run(scenario())


def test_a_purge_that_cannot_remove_an_archive_stops_and_says_so(tmp_path, monkeypatch):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)
            oldest = await _upload(receiver, node)
            newer = await _upload(receiver, node)
            _set_received(receiver, oldest, NOW - timedelta(days=30))
            _set_received(receiver, newer, NOW - timedelta(days=20))
            size = receiver._archive_bytes

            def refuse(relative):
                raise PermissionError(13, "Permission denied")

            monkeypatch.setattr(receiver._archive, "remove_sync", refuse)
            summary = await receiver.purge_expired(NOW)
            assert summary["complete"] is False and summary["uploads_purged"] == 0
            # Nothing was half-deleted: index, archive and counter all intact.
            assert receiver.database.upload_ids_sync() == {oldest, newer}
            assert _archived(receiver) == sorted([oldest, newer])
            assert receiver._archive_bytes == size
            assert (await receiver.status())["last_retention_run"]["complete"] is False

            monkeypatch.undo()
            summary = await receiver.purge_expired(NOW)
            assert summary["complete"] is True and summary["uploads_purged"] == 2
        finally:
            await receiver.stop()

    run(scenario())


def test_an_unreadable_index_stops_the_run_without_deleting_anything(tmp_path, monkeypatch):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)
            expired = await _upload(receiver, node)
            _set_received(receiver, expired, NOW - timedelta(days=30))

            def broken(self, cutoff, limit=100, held=()):
                raise sqlite3.DatabaseError("database disk image is malformed")

            monkeypatch.setattr(WardriveDatabase, "uploads_received_before_sync", broken)
            summary = await receiver.purge_expired(NOW)
            assert summary["complete"] is False and summary["uploads_purged"] == 0
            assert _archived(receiver) == [expired]
        finally:
            await receiver.stop()

    run(scenario())


def test_a_backlog_is_purged_in_batches_and_a_capped_run_is_resumed(tmp_path, monkeypatch):
    config = _configured(tmp_path)
    monkeypatch.setattr(receiver_module, "PURGE_BATCH", 2)

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)
            uploads = [await _upload(receiver, node) for _ in range(5)]
            for age, upload_id in enumerate(uploads):
                _set_received(receiver, upload_id, NOW - timedelta(days=40 - age))
            kept = await _upload(receiver, node)
            _set_received(receiver, kept, NOW - timedelta(days=1))

            # A run that hits its cap deletes the oldest first and reports
            # that it is not finished.
            monkeypatch.setattr(receiver_module, "PURGE_MAX_BATCHES", 1)
            summary = await receiver.purge_expired(NOW)
            assert (summary["uploads_purged"], summary["complete"]) == (2, False)
            assert receiver.database.upload_ids_sync() == {*uploads[2:], kept}

            monkeypatch.setattr(receiver_module, "PURGE_MAX_BATCHES", 200)
            summary = await receiver.purge_expired(NOW)
            assert (summary["uploads_purged"], summary["complete"]) == (3, True)
            assert receiver.database.upload_ids_sync() == {kept}
            assert receiver._archive_bytes == receiver._archive.size_bytes_sync()
        finally:
            await receiver.stop()

    run(scenario())


def test_an_exactly_full_last_batch_still_finishes(tmp_path, monkeypatch):
    config = _configured(tmp_path)
    monkeypatch.setattr(receiver_module, "PURGE_BATCH", 2)

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)
            for _ in range(4):
                _set_received(receiver, await _upload(receiver, node), NOW - timedelta(days=30))
            summary = await receiver.purge_expired(NOW)
            assert (summary["uploads_purged"], summary["complete"]) == (4, True)
        finally:
            await receiver.stop()

    run(scenario())


def test_retention_never_deletes_outside_the_archive_on_the_index_s_word(tmp_path):
    config = _configured(tmp_path)
    precious = tmp_path / "data" / "precious"

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)
            precious.mkdir()
            (precious / "keep.txt").write_text("not an upload")
            paths = ("../precious", "incoming", "../../data/precious", "/etc")
            uploads = []
            for path in paths:
                upload_id = await _upload(receiver, node)
                uploads.append(upload_id)
                _set_received(receiver, upload_id, NOW - timedelta(days=30))
                connection = sqlite3.connect(receiver.database.path)
                with connection:
                    connection.execute(
                        "UPDATE uploads SET archive_relative_path=? WHERE upload_id=?",
                        (path, upload_id),
                    )
                connection.close()

            summary = await receiver.purge_expired(NOW)
            # The rows have expired and go; no file is touched on their word.
            assert summary["uploads_purged"] == 4 and summary["complete"] is True
            assert (precious / "keep.txt").read_text() == "not an upload"
            assert (tmp_path / "data" / "archive" / "incoming").is_dir()
            # The archives those rows really belonged to are now unindexed:
            # still on disk, to be picked up at the next start.
            assert _archived(receiver) == sorted(uploads)
        finally:
            await receiver.stop()

    run(scenario())


def test_uploads_and_retention_share_the_size_counter_safely(tmp_path, monkeypatch):
    config = _configured(tmp_path)
    monkeypatch.setattr(receiver_module, "PURGE_BATCH", 3)

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)
            for _ in range(12):
                _set_received(receiver, await _upload(receiver, node), NOW - timedelta(days=30))
            results = await asyncio.gather(
                receiver.purge_expired(NOW),
                receiver.purge_expired(NOW),
                *(_upload(receiver, node, key=f"during-{n}") for n in range(8)),
            )
            assert results[0]["uploads_purged"] + results[1]["uploads_purged"] == 12
            assert len(receiver.database.upload_ids_sync()) == 8
            assert receiver._archive_bytes == receiver._archive.size_bytes_sync() > 0
        finally:
            await receiver.stop()

    run(scenario())


def test_an_upload_waits_for_the_batch_being_purged(tmp_path, monkeypatch):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        release = threading.Event()
        try:
            node = await _node(receiver)
            expired = await _upload(receiver, node)
            _set_received(receiver, expired, NOW - timedelta(days=30))
            inside = threading.Event()
            real = receiver._archive.remove_sync

            def held(relative):
                inside.set()
                assert release.wait(10)
                return real(relative)

            monkeypatch.setattr(receiver._archive, "remove_sync", held)
            purge = asyncio.create_task(receiver.purge_expired(NOW))
            assert await asyncio.to_thread(inside.wait, 10)
            upload = asyncio.create_task(_upload(receiver, node, key="meanwhile"))
            # The batch holds the lock: the upload is neither stored nor refused.
            done, _ = await asyncio.wait({upload}, timeout=0.3)
            assert not done and receiver.database.upload_ids_sync() == {expired}
            release.set()
            stored = await upload
            assert (await purge)["uploads_purged"] == 1
            assert receiver.database.upload_ids_sync() == {stored}
            assert receiver._archive_bytes == receiver._archive.size_bytes_sync()
        finally:
            release.set()
            await receiver.stop()

    run(scenario())


def test_two_retention_runs_never_overlap(tmp_path, monkeypatch):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        try:
            running = 0
            most = 0
            guard = threading.Lock()
            real = receiver._archive.expire_quarantine_sync

            def watched(cutoff):
                nonlocal running, most
                with guard:
                    running += 1
                    most = max(most, running)
                time.sleep(0.05)
                try:
                    return real(cutoff)
                finally:
                    with guard:
                        running -= 1

            monkeypatch.setattr(receiver._archive, "expire_quarantine_sync", watched)
            summaries = await asyncio.gather(*(receiver.purge_expired(NOW) for _ in range(4)))
            assert most == 1 and all(summary["complete"] for summary in summaries)
        finally:
            await receiver.stop()

    run(scenario())


# -- the receiver: quarantine -----------------------------------------------------


def test_an_archive_that_cannot_be_indexed_is_quarantined_at_start(tmp_path):
    config = _configured(tmp_path, quarantine_days=7)
    archive_root = tmp_path / "data" / "archive"

    async def scenario():
        receiver = await _started(config)
        node = await _node(receiver)
        intact = await _upload(receiver, node)
        await receiver.stop()

        # What a crash between "archived" and "indexed" can leave behind, plus
        # damage done to the directory by hand.
        archive = ArchiveStore(archive_root)
        archive.write_sync(
            "b" * 32,
            datetime.now(UTC),
            "json",
            b"\xff\xfe not json",
            {"submission_id": "b" * 32, "format": "json"},
        )
        archive.write_sync(
            "c" * 32,
            datetime.now(UTC),
            "csv",
            CSV_UPLOAD,
            {"submission_id": "c" * 32, "format": "csv", "content_type": "text/csv"},
        )
        torn, _ = archive.write_sync(
            "d" * 32, datetime.now(UTC), "csv", CSV_UPLOAD, {"submission_id": "d" * 32}
        )
        (archive_root / torn / "metadata.json").write_text("{")

        restarted = await _started(config)
        try:
            # The service starts, the good archive is recovered, the bad ones
            # are set aside with their reasons, and nothing was deleted.
            assert restarted.database.upload_ids_sync() == {intact, "c" * 32}
            assert _archived(restarted) == sorted([intact, "c" * 32])
            reasons = _quarantined(restarted)
            assert sorted(reasons.values()) == ["index_failed", "unreadable_metadata"]
            for name in reasons:
                kept = archive_root / "quarantine" / name / "entry"
                assert any(kept.glob("payload.*"))
            status = await restarted.status()
            assert status["quarantined"] == 2 and status["quarantine_bytes"] > 0
            assert status["quarantine_days"] == 7
            # Quarantined bytes do not count against the archive quota.
            assert restarted._archive_bytes == restarted._archive.size_bytes_sync()

            # Kept for its own period, then deleted by the same run as retention.
            now = datetime.now(UTC)
            summary = await restarted.purge_expired(now + timedelta(days=6, hours=23))
            assert summary["quarantine_expired"] == 0 and len(_quarantined(restarted)) == 2
            summary = await restarted.purge_expired(now + timedelta(days=7, minutes=1))
            assert summary["quarantine_expired"] == 2
            assert (await restarted.status())["quarantined"] == 0
        finally:
            await restarted.stop()

        # And the next start finds nothing left to quarantine.
        again = await _started(config)
        try:
            assert (await again.status())["quarantined"] == 0
            assert again.database.upload_ids_sync() == {intact, "c" * 32}
        finally:
            await again.stop()

    run(scenario())


def test_a_run_that_leaves_quarantine_behind_is_not_reported_complete(tmp_path, monkeypatch):
    config = _configured(tmp_path, quarantine_days=1)
    archive_root = tmp_path / "data" / "archive"

    async def scenario():
        archive = ArchiveStore(archive_root)
        archive.prepare_sync()
        archive.write_sync(
            "d" * 32, datetime.now(UTC), "csv", CSV_UPLOAD, {"submission_id": "e" * 32}
        )
        receiver = await _started(config)
        try:
            assert list(_quarantined(receiver).values()) == ["id_mismatch"]
            later = datetime.now(UTC) + timedelta(days=2)
            _refuse_deleting(monkeypatch, "d" * 32)
            summary = await receiver.purge_expired(later)
            assert (summary["quarantine_expired"], summary["complete"]) == (0, False)
            assert (await receiver.status())["quarantined"] == 1

            monkeypatch.undo()
            summary = await receiver.purge_expired(later)
            assert (summary["quarantine_expired"], summary["complete"]) == (1, True)

            # The whole quarantine directory unreadable: reported, not raised.
            def unreadable(cutoff):
                raise OSError(5, "Input/output error")

            monkeypatch.setattr(receiver._archive, "expire_quarantine_sync", unreadable)
            summary = await receiver.purge_expired(later)
            assert (summary["quarantine_expired"], summary["complete"]) == (0, False)
        finally:
            await receiver.stop()

    run(scenario())


def test_a_discarded_upload_that_cannot_be_deleted_is_still_not_stored(tmp_path, monkeypatch):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        try:
            node = await _node(receiver)

            def index_fails(self, *args, **kwargs):
                raise sqlite3.OperationalError("database or disk is full")

            monkeypatch.setattr(WardriveDatabase, "ingest_upload_sync", index_fails)
            _refuse_deleting(monkeypatch, "removed-")
            with pytest.raises(IngestRejected) as refused:
                await _upload(receiver, node, key="k")
            # The sender is told it failed, and nothing is left where the next
            # start would index it behind the sender's back.
            assert (refused.value.status, refused.value.code) == (500, "storage_error")
            assert _archived(receiver) == [] and receiver._archive_bytes == 0
        finally:
            await receiver.stop()

    run(scenario())


def test_a_storage_failure_during_recovery_does_not_quarantine_good_data(tmp_path, monkeypatch):
    config = _configured(tmp_path)
    archive_root = tmp_path / "data" / "archive"

    async def scenario():
        receiver = await _started(config)
        await receiver.stop()
        archive = ArchiveStore(archive_root)
        archive.write_sync(
            "c" * 32,
            datetime.now(UTC),
            "csv",
            CSV_UPLOAD,
            {"submission_id": "c" * 32, "format": "csv", "content_type": "text/csv"},
        )

        real = WardriveDatabase.ingest_upload_sync

        def full(self, *args, **kwargs):
            raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr(WardriveDatabase, "ingest_upload_sync", full)
        degraded = await _started(config)
        try:
            # Not indexed, and not set aside either: it is still an upload.
            assert degraded.database.upload_ids_sync() == set()
            assert _archived(degraded) == ["c" * 32]
            assert (await degraded.status())["quarantined"] == 0
        finally:
            await degraded.stop()

        monkeypatch.setattr(WardriveDatabase, "ingest_upload_sync", real)
        recovered = await _started(config)
        try:
            assert recovered.database.upload_ids_sync() == {"c" * 32}
        finally:
            await recovered.stop()

    run(scenario())


def test_start_rewrites_receipt_times_an_older_version_stored(tmp_path):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        node = await _node(receiver)
        legacy = await _upload(receiver, node)
        _set_received(receiver, legacy, "garbage")
        # Unreadable as a time, so retention cannot see it.
        assert (await receiver.purge_expired(NOW + timedelta(days=3650)))["uploads_purged"] == 0
        await receiver.stop()

        restarted = await _started(config)
        try:
            stored = restarted.database.get_upload_sync(legacy)["received_at"]
            assert stored.endswith("+00:00") and datetime.fromisoformat(stored)
            summary = await restarted.purge_expired(datetime.now(UTC) + timedelta(days=15))
            assert summary["uploads_purged"] == 1
        finally:
            await restarted.stop()

    run(scenario())


# -- the timer, the admin API and the command line -------------------------------


def test_retention_runs_on_a_timer_and_survives_a_failed_run(tmp_path, monkeypatch):
    root = short_directory()
    config = replace(_configured(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))
    monkeypatch.setattr(server_module, "MAINTENANCE_FIRST_RUN", 0.02)
    monkeypatch.setattr(server_module, "MAINTENANCE_INTERVAL", 0.02)

    async def scenario():
        service = Service(config)
        calls = []
        real = service.receiver.purge_expired

        async def sometimes_broken(now=None):
            calls.append(len(calls))
            if len(calls) == 1:
                raise RuntimeError("first run fails")
            return await real(now)

        monkeypatch.setattr(service.receiver, "purge_expired", sometimes_broken)
        await service.start()
        try:
            node = await _node(service.receiver)
            expired = await _upload(service.receiver, node)
            _set_received(service.receiver, expired, datetime.now(UTC) - timedelta(days=30))
            for _ in range(200):
                if expired not in service.receiver.database.upload_ids_sync():
                    break
                await asyncio.sleep(0.02)
            # Nobody asked for this purge: the timer did it, after a failed run.
            assert service.receiver.database.upload_ids_sync() == set()
            assert len(calls) >= 2
            task = service._maintenance_task
            assert task is not None and not task.done()
        finally:
            await service.stop()
        assert task.cancelled() and service._maintenance_task is None
        settled = len(calls)
        await asyncio.sleep(0.1)
        assert len(calls) == settled

    try:
        run(scenario())
    finally:
        cleanup(root)


def test_the_timer_does_not_run_before_its_first_delay(tmp_path):
    # With the real delays nothing is purged while a test-length service runs,
    # so a start that fails or a quick restart cannot race a purge.
    assert server_module.MAINTENANCE_FIRST_RUN >= 30
    assert 600 <= server_module.MAINTENANCE_INTERVAL <= 86400


def test_retention_can_be_run_on_demand_through_the_admin_socket(tmp_path, capsys):
    root = short_directory()
    config = replace(_configured(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))
    sock = str(config.admin.socket)

    async def scenario():
        service = Service(config)
        await service.start()
        try:
            node = await _node(service.receiver)
            expired = await _upload(service.receiver, node)
            kept = await _upload(service.receiver, node)
            _set_received(service.receiver, expired, datetime.now(UTC) - timedelta(days=30))

            code = await asyncio.to_thread(cli.main, ["purge", "--socket", sock])
            captured = capsys.readouterr()
            assert code == 0
            summary = json.loads(captured.out)
            assert summary["uploads_purged"] == 1 and summary["complete"] is True
            assert service.receiver.database.upload_ids_sync() == {kept}

            code = await asyncio.to_thread(cli.main, ["status", "--socket", sock])
            status = json.loads(capsys.readouterr().out)
            assert code == 0 and status["last_retention_run"] == summary
            assert status["retention_days"] == 14 and status["quarantined"] == 0
        finally:
            await service.stop()

    try:
        run(scenario())
    finally:
        cleanup(root)


def test_the_retention_route_takes_post_only(tmp_path):
    config = _configured(tmp_path)

    async def scenario():
        receiver = await _started(config)
        client = TestClient(TestServer(build_admin_app(receiver)))
        await client.start_server()
        try:
            assert (await client.get("/v1/retention/run")).status == 405
            response = await client.post("/v1/retention/run")
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            body = await response.json()
            assert set(body) == {
                "ran_at",
                "cutoff",
                "uploads_purged",
                "bytes_freed",
                "quarantine_expired",
                "complete",
            }
        finally:
            await client.close()
            await receiver.stop()

    run(scenario())
