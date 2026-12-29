"""Nothing is written while the app's files are copied, and every copy is a whole one.

The Supervisor runs the receiver's command line before and after it copies the files.
``_copy`` stands for it: it reads the files one after the other in small parts, slowly, as
a copy of a large index on a slow disk does.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer
from service_helpers import (
    CSV_UPLOAD,
    INGEST_PATH,
    bearer,
    cleanup,
    make_config,
    run,
    short_directory,
)

from wardrive_receiver.service import cli
from wardrive_receiver.service import hold as hold_module
from wardrive_receiver.service import ingest as ingest_module
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service.admin import build_admin_app
from wardrive_receiver.service.cli import main
from wardrive_receiver.service.errors import BACKUP_RUNNING
from wardrive_receiver.service.ingest import build_ingest_app
from wardrive_receiver.service.receiver import Receiver
from wardrive_receiver.service.server import Service
from wardrive_receiver.service.settings import AdminConfig

BUSY = (503, {"error": BACKUP_RUNNING.code})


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
        _, token = await receiver.add_source("Node North")
        async with asyncio.timeout(60):  # Rather a failure than a wait for the backup's end.
            return await body(*clients, receiver, token)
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


def _drive(names: int) -> bytes:
    rows = [f"02:00:00:00:{n >> 8:02x}:{n & 255:02x},Example {n},WIFI" for n in range(names)]
    return "\n".join(["MAC,SSID,Type", *rows]).encode()


def _copy(source: Path, target: Path, pause: float) -> None:
    """Copy each file in parts, and leave time for changes between them."""
    for path in sorted(source.rglob("*")):
        there = target / path.relative_to(source)
        if path.is_dir():
            there.mkdir(parents=True, exist_ok=True)
            continue
        there.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("rb") as reading, there.open("wb") as writing:
                while part := reading.read(64 * 1024):
                    writing.write(part)
                    time.sleep(pause)
        except FileNotFoundError:
            continue  # the Supervisor passes over it as well


def _sound(data: Path) -> set[str]:
    """The uploads of an index that is whole."""
    with closing(sqlite3.connect(data / "wardrive.sqlite3")) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        return {row[0] for row in db.execute("SELECT upload_id FROM uploads")}


def test_every_copy_that_is_made_between_uploads_is_whole(tmp_path):
    """Uploads never stop coming, and each is retried until it is taken, as a node does."""
    config = make_config(tmp_path, aggregate_per_minute=10**6)
    payload = _drive(300)

    async def body(ingest, admin, receiver, token):
        await receiver.update_source(receiver.list_sources()[0]["source_id"], quota_per_hour=10_000)
        stored: list[str] = []
        refused = 0
        is_over = False

        async def node(name: int) -> None:
            nonlocal refused
            number = 0
            while not is_over:
                status, answer = await _upload(ingest, token, f"{name}-{number}", payload)
                if status == 200:
                    stored.append(answer["upload_id"])
                    number += 1
                else:
                    assert (status, answer) in (BUSY, (503, {"error": "busy"}))
                    refused += answer["error"] == BACKUP_RUNNING.code
                    await asyncio.sleep(0.005)

        nodes = [asyncio.create_task(node(name)) for name in range(2)]
        for number in range(6):
            await asyncio.sleep(0.2)
            assert await _ask(admin, "POST", "/v1/backup/begin") == (
                200,
                {"nothing_is_written": True},
            )
            before = set(stored)
            target = tmp_path / f"backup-{number}"
            await asyncio.to_thread(_copy, config.storage.data_dir, target, 0.002)
            assert set(stored) - before <= receiver.database.upload_ids_sync()
            assert (await _ask(admin, "POST", "/v1/backup/end"))[0] == 200
            assert _sound(target) >= before and before
        is_over = True
        await asyncio.gather(*nodes)
        assert refused > 0

    run(_with(config, body))


def test_reading_goes_on_and_every_change_is_refused_at_once(tmp_path):
    async def body(ingest, admin, receiver, token):
        upload_id = (await _upload(ingest, token))[1]["upload_id"]
        source_id = receiver.list_sources()[0]["source_id"]
        assert await receiver.begin_backup() is True

        refusal = await ingest.post(
            INGEST_PATH, data=CSV_UPLOAD, headers={**bearer(token), "Content-Type": "text/csv"}
        )
        assert (refusal.status, await refusal.json()) == BUSY
        assert refusal.headers["Retry-After"] == "60"
        # Only a node that gives its token is told.
        assert (await _upload(ingest, "x" * 43))[0] == 401
        for method, path, sent in (
            ("POST", "/v1/sources", {"name": "two"}),
            ("DELETE", f"/v1/sources/{source_id}", None),
            ("DELETE", f"/v1/data/uploads/{upload_id}", {"confirm": upload_id}),
            ("PATCH", "/v1/data/observations/1", {"note": "x"}),
            ("POST", "/v1/retention/run", None),
            ("POST", "/v1/data/reindex", None),
            ("POST", "/v1/data/rebuild", {"confirm": "rebuild"}),
            ("POST", f"/v1/data/uploads/{upload_id}/original", None),
            ("GET", "/v1/diagnostics", None),  # it is audited
        ):
            assert await _ask(admin, method, path, json=sent) == BUSY, (method, path)
        status = (await _ask(admin, "GET", "/v1/status"))[1]
        assert (status["backup_running"], status["uploads"]) == (1, 1)
        assert (await _ask(admin, "GET", "/v1/data/uploads"))[1]["total"] == 1
        assert (await _ask(admin, "POST", "/v1/events/first-seen/take"))[0] == 200

        receiver.end_backup()
        assert (await _upload(ingest, token, "two"))[0] == 200
        assert (await _ask(admin, "GET", "/v1/status"))[1]["backup_running"] == 0

    run(_with(make_config(tmp_path), body))


def test_an_upload_that_is_being_stored_is_finished_first(tmp_path, monkeypatch):
    stores = receiver_module.WardriveDatabase.ingest_upload_sync
    storing, go_on = threading.Event(), threading.Event()

    def slowly(self, *args, **kwargs):
        storing.set()
        assert go_on.wait(10)
        return stores(self, *args, **kwargs)

    monkeypatch.setattr(receiver_module.WardriveDatabase, "ingest_upload_sync", slowly)

    async def body(ingest, _admin, receiver, token):
        upload = asyncio.create_task(_upload(ingest, token))
        await asyncio.to_thread(storing.wait, 10)
        backup = asyncio.create_task(receiver.begin_backup())
        await asyncio.sleep(0.05)
        assert not backup.done()
        assert await _upload(ingest, token, "two") == BUSY
        go_on.set()
        assert await backup is True
        assert (await upload)[0] == 200

    run(_with(make_config(tmp_path), body))


def test_a_backup_does_not_wait_for_ever(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(receiver_module, "BACKUP_WAIT", 0.05)

    async def body(_ingest, admin, receiver, _token):
        go_on = threading.Event()
        slow = asyncio.create_task(receiver.change(go_on.wait))
        await asyncio.sleep(0)
        answer = await _ask(admin, "POST", "/v1/backup/begin")
        assert answer == (200, {"nothing_is_written": False})
        go_on.set()
        await slow

    run(_with(make_config(tmp_path), body))
    assert "may have to be made anew when it is restored" in caplog.text


def test_work_in_the_background_waits_and_is_done_afterwards(tmp_path):
    async def body(ingest, _admin, receiver, token):
        upload_id = (await _upload(ingest, token))[1]["upload_id"]
        with receiver.database._connect() as db:
            db.execute("UPDATE uploads SET received_at='2020-01-01T00:00:00+00:00'")
        await receiver.begin_backup()
        retention = asyncio.create_task(receiver.purge_expired())
        await asyncio.sleep(0.05)
        assert not retention.done()
        assert receiver.database.upload_ids_sync() == {upload_id}
        receiver.end_backup()
        assert (await retention)["complete"] is True
        assert receiver.database.upload_ids_sync() == set()

    run(_with(make_config(tmp_path), body))


def test_nothing_keeps_an_upload_waiting_for_the_end_of_a_backup(tmp_path, monkeypatch):
    """Its body arrived while the backup began, and so did what waits for the backup."""
    reads = ingest_module._read_body
    arriving, go_on = asyncio.Event(), asyncio.Event()

    async def slowly(*args):
        body = await reads(*args)
        arriving.set()
        await go_on.wait()
        return body

    monkeypatch.setattr(ingest_module, "_read_body", slowly)

    async def body(ingest, _admin, receiver, token):
        upload = asyncio.create_task(_upload(ingest, token))
        await arriving.wait()
        assert await receiver.begin_backup() is True
        waiting = [
            asyncio.create_task(work)
            for work in (receiver.purge_expired(), receiver._check(None), receiver.purge_expired())
        ]
        await asyncio.sleep(0.05)
        go_on.set()
        assert await asyncio.wait_for(upload, 5) == BUSY
        assert not any(task.done() for task in waiting)
        receiver.end_backup()
        await asyncio.gather(*waiting)

    run(_with(make_config(tmp_path), body))


def test_what_was_being_read_when_the_backup_began_is_refused_and_does_not_wait(
    tmp_path, monkeypatch
):
    """An export is in the audit trail, or it is not handed out."""
    exports = receiver_module.WardriveDatabase.export_observations_sync
    reading, go_on = threading.Event(), threading.Event()

    def slowly(self, *args, **kwargs):
        reading.set()
        assert go_on.wait(10)
        return exports(self, *args, **kwargs)

    monkeypatch.setattr(receiver_module.WardriveDatabase, "export_observations_sync", slowly)

    async def body(ingest, admin, receiver, token):
        assert (await _upload(ingest, token))[0] == 200
        asked = {"format": "json", "profile": "share_safe"}
        export = asyncio.create_task(_ask(admin, "POST", "/v1/data/export", json=asked))
        await asyncio.to_thread(reading.wait, 10)
        assert await receiver.begin_backup() is True
        go_on.set()
        assert await asyncio.wait_for(export, 5) == BUSY

    run(_with(make_config(tmp_path), body))


def test_a_change_of_several_steps_is_in_the_backup_as_a_whole(tmp_path, monkeypatch):
    writes = receiver_module.write_json_atomic
    begun, go_on = threading.Event(), threading.Event()

    def slowly(*args):
        writes(*args)
        begun.set()
        assert go_on.wait(10)

    async def body(_ingest, admin, receiver, _token):
        monkeypatch.setattr(receiver_module, "write_json_atomic", slowly)
        adding = asyncio.create_task(_ask(admin, "POST", "/v1/sources", json={"name": "two"}))
        await asyncio.to_thread(begun.wait, 10)
        backup = asyncio.create_task(receiver.begin_backup())
        await asyncio.sleep(0.05)
        assert not backup.done()
        go_on.set()
        assert await backup is True
        # The line about it is in the audit trail as well by now.
        assert receiver.database.audit_log_sync()["total"] == 2
        assert (await asyncio.wait_for(adding, 5))[0] == 201

    run(_with(make_config(tmp_path), body))


def test_uploads_are_taken_again_when_nobody_says_that_the_backup_is_done(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(hold_module, "LIMIT", 0.1)

    async def body(ingest, _admin, receiver, token):
        await receiver.begin_backup()
        await receiver.begin_backup()  # a second one gives it the whole time again
        assert await _upload(ingest, token) == BUSY
        await asyncio.sleep(0.2)
        assert (await _upload(ingest, token))[0] == 200
        receiver.end_backup()  # too late, and no harm

    run(_with(make_config(tmp_path), body))
    assert "the backup is done: uploads and changes are taken again" in caplog.text


def test_one_backup_right_after_the_other(monkeypatch):
    monkeypatch.setattr(hold_module, "LIMIT", 0.3)

    async def body():
        hold = hold_module.Hold()
        done = []

        async def change():
            async with hold.change():
                done.append(hold.is_on)

        assert await hold.begin(1)
        waiting = asyncio.create_task(change())
        await asyncio.sleep(0.2)
        assert hold.end() >= 0.2
        assert await hold.begin(1)
        # The second one has all of its time, and what waited for the first waits on.
        await asyncio.sleep(0.2)
        assert await hold.begin(1)
        await asyncio.sleep(0.2)
        assert hold.is_on and not done
        assert hold.end() >= 0.4 and hold.end() is None
        await waiting
        assert done == [False]

    asyncio.run(body())


def test_what_waits_for_a_backup_does_not_outlive_the_receiver(tmp_path):
    async def body():
        receiver = Receiver(make_config(tmp_path))
        await receiver.start()
        await receiver.begin_backup()
        waiting = asyncio.create_task(receiver._run(lambda: None))
        await asyncio.sleep(0)
        await receiver.stop()
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(waiting, 5)

    asyncio.run(body())


def test_what_was_deleted_is_not_in_the_backup(tmp_path):
    """Somebody who reads keeps the write-ahead log from being emptied."""

    async def body(ingest, _admin, receiver, token):
        upload_id = (await _upload(ingest, token))[1]["upload_id"]
        with receiver.database._read() as reading:
            reading.execute("SELECT * FROM observations").fetchone()
            assert receiver.database.delete_rows_sync(upload_id, time.monotonic() + 5)
            assert receiver.database.log_is_left
        assert await receiver.begin_backup() is True
        for path in receiver._data_dir.glob("wardrive.sqlite3*"):
            assert b"test-network" not in path.read_bytes(), path.name

    run(_with(make_config(tmp_path), body))


# -- the command line that the Supervisor runs -------------------------------------


def _command(path: Path, name: str) -> int:
    return main([name, "--socket", str(path)])


def test_the_two_commands_hold_a_running_receiver(tmp_path, capsys):
    root = short_directory()
    config = make_config(root)

    async def body():
        service = Service(config)
        await service.start()
        try:
            path = config.admin.socket
            assert await asyncio.to_thread(_command, path, "backup-begin") == 0
            assert service.receiver.is_being_backed_up
            assert await asyncio.to_thread(main, ["status", "--socket", str(path)]) == 0
            assert json.loads(capsys.readouterr().out)["backup_running"] == 1
            assert await asyncio.to_thread(_command, path, "backup-end") == 0
            assert not service.receiver.is_being_backed_up
            # Stopped in the middle of a backup: nothing is waited for.
            assert await asyncio.to_thread(_command, path, "backup-begin") == 0
            waiting = asyncio.create_task(service.receiver.purge_expired())
            await asyncio.sleep(0)
        finally:
            await asyncio.wait_for(service.stop(), 10)
        await asyncio.gather(waiting, return_exceptions=True)

    try:
        run(body())
    finally:
        cleanup(root)


def test_a_backup_waits_for_a_receiver_that_is_starting(monkeypatch, capsys):
    """It writes to its index before it has a socket to be told of the backup on."""
    root = short_directory()
    config = make_config(root)
    recovers = Receiver._recover_sync
    begun, go_on = threading.Event(), threading.Event()

    def slowly(self, database):
        begun.set()
        assert go_on.wait(10)
        return recovers(self, database)

    monkeypatch.setattr(Receiver, "_recover_sync", slowly)

    async def body():
        service = Service(config)
        starting = asyncio.create_task(service.start())
        await asyncio.to_thread(begun.wait, 10)
        path = config.admin.socket
        backup = asyncio.create_task(asyncio.to_thread(_command, path, "backup-begin"))
        await asyncio.sleep(0.3)
        assert not backup.done()
        go_on.set()
        await starting
        try:
            assert await backup == 0
            assert service.receiver.is_being_backed_up
        finally:
            await service.stop()

    try:
        run(body())
    finally:
        cleanup(root)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("name", ["backup-begin", "backup-end"])
def test_the_commands_never_fail(tmp_path, monkeypatch, name, capsys):
    """The Supervisor gives up the whole backup if one of them does."""
    monkeypatch.setattr(cli, "_START_TIMEOUT", 0.5)
    path = tmp_path / "receiver" / "admin.sock"
    assert _command(path, name) == 0  # the receiver is off
    assert capsys.readouterr().err == ""
    path.parent.mkdir()
    assert _command(path, name) == 0  # it does not get as far as its socket
    assert ("may have to be made anew" in capsys.readouterr().err) == (name == "backup-begin")
    path.write_text("no socket")
    assert _command(path, name) == 0
    assert "warning" in capsys.readouterr().err


def test_the_app_names_these_commands_to_the_supervisor(monkeypatch):
    addon = Path(__file__).parents[2] / "addon"
    manifest = yaml.safe_load((addon / "config.yaml").read_text(encoding="utf-8"))
    # The app is not stopped for a backup, so it has to be told of one.
    assert manifest.get("backup", "hot") == "hot"
    asked = []
    monkeypatch.setattr(cli, "_hook", lambda command, socket: asked.append((command, socket)) or 0)
    script = (addon / "backup.sh").read_text(encoding="utf-8")
    for hook, side in (("backup_pre", "begin"), ("backup_post", "end")):
        assert manifest[hook] == f"/backup.sh {side}"
        assert f'"${{programs}}/wardrive-receiver" backup-{side}\n' in script.replace(" ;;", "")
        assert main([f"backup-{side}"]) == 0
    assert asked == [("backup-begin", AdminConfig().socket), ("backup-end", AdminConfig().socket)]


def test_a_backup_is_made_whatever_goes_wrong_in_the_command(tmp_path, monkeypatch, capsys):
    def fails(*_args, **_kwargs):
        raise RuntimeError("no idea")

    monkeypatch.setattr(cli, "call", fails)
    (tmp_path / "admin.sock").write_text("")
    assert _command(tmp_path / "admin.sock", "backup-begin") == 0
    assert "warning: no idea" in capsys.readouterr().err
