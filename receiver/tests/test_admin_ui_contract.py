"""The admin UI's node management, against the real receiver.

The bridge's own tests (``bridge/tests/test_receiver_admin.py``) drive the UI in
front of a stand-in for the receiver. This file removes the stand-in: the real
service on a real Unix socket, the real UI application in front of it, and a
real upload with the credential the UI handed out. It also pins the values the
two packages must agree on, which neither can import from the other at run
time (they ship as separate programs).
"""

from __future__ import annotations

import asyncio
import re
import shutil
import sqlite3
import ssl
import subprocess
from dataclasses import replace
from functools import partial
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from service_helpers import (
    CSV_UPLOAD,
    INGEST_PATH,
    bearer,
    cleanup,
    make_config,
    run,
    short_directory,
    with_ingest,
)

from biscuit_bridge import receiver_admin, receiver_diagnostics, receiver_errors
from biscuit_bridge.access import WRITE_HEADER
from biscuit_bridge.receiver_admin import ReceiverAdmin
from biscuit_bridge.receiver_entities import (
    DEVICE_DETECTED,
    PROBLEM_KEY,
    SENSORS,
    ReceiverMonitor,
)
from biscuit_bridge.receiver_errors import DATA_FROM_NEWER_RELEASE, ReceiverError
from biscuit_bridge.webui import build_app
from wardrive_receiver import security
from wardrive_receiver.schema import DB_SCHEMA_VERSION
from wardrive_receiver.service import admin as receiver_api
from wardrive_receiver.service import certificate, errors, state
from wardrive_receiver.service.server import Service
from wardrive_receiver.service.settings import AdminConfig, EventsConfig

WRITE = {WRITE_HEADER: "1"}
SERVICE_SOURCES = Path(receiver_api.__file__).resolve().parent


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}


def _with_ui(tmp_path, body, **ingest):
    """Run ``body(ui, upload)`` with the UI in front of a running receiver.

    ``upload(token)`` sends one capture to the real upload endpoint and returns
    the HTTP status.
    """
    root = short_directory()
    config = replace(
        make_config(tmp_path, **ingest), admin=AdminConfig(socket=root / "run" / "admin.sock")
    )

    async def scenario():
        service = Service(config)
        await service.start()
        ui = TestClient(
            TestServer(build_app(StubRunner(), (), ReceiverAdmin(str(config.admin.socket))))
        )
        await ui.start_server()

        async def upload(token: str) -> int:
            url = f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}"
            headers = {**bearer(token), "Content-Type": "text/csv"}
            async with ui.session.post(url, data=CSV_UPLOAD, headers=headers) as response:
                return response.status

        try:
            return await body(ui, upload)
        finally:
            await ui.close()
            await service.stop()

    try:
        return run(scenario())
    finally:
        cleanup(root)


async def _json(response) -> tuple[int, dict]:
    return response.status, await response.json()


def test_a_node_registered_in_the_ui_can_upload_until_it_is_revoked(tmp_path):
    async def body(ui, upload):
        async with ui.get("/app/api/receiver") as resp:
            status, empty = await _json(resp)
        assert status == 200 and empty["reachable"] is True and empty["sources"] == []

        async with ui.post(
            "/app/api/receiver/nodes",
            json={"name": "  North   gate ", "quota_per_hour": 5},
            headers=WRITE,
        ) as resp:
            status, issued = await _json(resp)
            assert resp.headers["Cache-Control"] == "no-store"
        assert status == 201
        node, token = issued["source_id"], issued["token"]
        assert security.token_is_strong(token)
        assert await upload(token) == 200
        assert await upload("x" * len(token)) == 401

        async with ui.get("/app/api/receiver") as resp:
            _, listed = await _json(resp)
        assert listed["sources"] == [
            {"source_id": node, "name": "North gate", "enabled": True, "quota_per_hour": 5}
        ]
        assert listed["status"]["sources"] == 1 and listed["status"]["uploads"] == 1
        assert listed["status"]["observations"] == 2
        # The credential is in the one answer that issued it and nowhere else.
        assert token not in str(listed)

        async with ui.post(f"/app/api/receiver/nodes/{node}/rotate", headers=WRITE) as resp:
            status, rotated = await _json(resp)
        assert status == 200 and rotated["source_id"] == node and rotated["token"] != token
        assert await upload(token) == 401
        assert await upload(rotated["token"]) == 200

        async with ui.patch(
            f"/app/api/receiver/nodes/{node}", json={"enabled": False}, headers=WRITE
        ) as resp:
            assert await _json(resp) == (200, {"source_id": node})
        # A disabled node is answered like an unknown one: 401, no detail.
        assert await upload(rotated["token"]) == 401
        async with ui.get("/app/api/receiver") as resp:
            assert (await resp.json())["sources"][0]["enabled"] is False

        async with ui.patch(
            f"/app/api/receiver/nodes/{node}",
            json={"enabled": True, "quota_per_hour": security.MAX_SOURCE_QUOTA_PER_HOUR},
            headers=WRITE,
        ) as resp:
            assert resp.status == 200
        assert await upload(rotated["token"]) == 200

        async with ui.delete(f"/app/api/receiver/nodes/{node}", headers=WRITE) as resp:
            assert await _json(resp) == (200, {"source_id": node})
        assert await upload(rotated["token"]) == 401
        async with ui.delete(f"/app/api/receiver/nodes/{node}", headers=WRITE) as resp:
            assert await _json(resp) == (404, {"error": "source_not_found"})

    _with_ui(tmp_path, body)


def test_the_receivers_refusals_reach_the_ui_as_codes_it_knows(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "MAX_SOURCE_COUNT", 1)

    async def body(ui, upload):
        async with ui.post("/app/api/receiver/nodes", json={"name": "one"}, headers=WRITE) as resp:
            status, first = await _json(resp)
        assert status == 201
        async with ui.post("/app/api/receiver/nodes", json={"name": "two"}, headers=WRITE) as resp:
            assert await _json(resp) == (409, {"error": "maximum_sources"})
        absent = "0" * 16
        assert absent != first["source_id"]
        async with ui.post(f"/app/api/receiver/nodes/{absent}/rotate", headers=WRITE) as resp:
            assert await _json(resp) == (404, {"error": "source_not_found"})
        async with ui.patch(
            f"/app/api/receiver/nodes/{absent}", json={"enabled": False}, headers=WRITE
        ) as resp:
            assert await _json(resp) == (404, {"error": "source_not_found"})

    _with_ui(tmp_path, body)


class Published:
    def __init__(self) -> None:
        self.messages: list[tuple[str, object]] = []

    def publish_receiver_available(self, available: bool) -> None:
        self.messages.append(("available", available))

    def publish_receiver_state(self, state) -> None:
        self.messages.append(("state", dict(state)))

    is_connected = True

    def publish_receiver_events_entity(self, enabled: bool) -> None:
        self.messages.append(("events_entity", enabled))

    def publish_receiver_event(self, event) -> bool:
        self.messages.append(("event", dict(event)))
        return True


def test_first_seen_events_pass_from_the_real_receiver_to_the_publisher(tmp_path):
    """Switched on: the entity is offered, and each new device is one event.

    The bridge's own projection runs on the real receiver's answer, so a field
    the receiver renamed would show here as an event dropped or a value lost.
    """
    root = short_directory()
    config = replace(
        make_config(tmp_path),
        admin=AdminConfig(socket=root / "run" / "admin.sock"),
        events=EventsConfig(first_seen=True),
    )

    async def scenario():
        admin = ReceiverAdmin(str(config.admin.socket))
        published = Published()
        monitor = ReceiverMonitor(admin, published)
        service = Service(config)
        await service.start()
        try:
            issued = await admin.add("North gate")
            url = f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}"
            headers = {**bearer(issued["token"]), "Content-Type": "text/csv"}
            async with aiohttp.ClientSession() as session:
                for _ in range(2):  # the second upload holds no new device
                    async with session.post(url, data=CSV_UPLOAD, headers=headers) as response:
                        assert response.status == 200
            await monitor.poll_once()
            await monitor.poll_once()
        finally:
            await service.stop()
        return published.messages

    try:
        messages = run(scenario())
    finally:
        cleanup(root)

    assert ("events_entity", True) in messages
    events = [value for kind, value in messages if kind == "event"]
    assert len(events) == 2
    assert {event["technology"] for event in events} == {"WIFI", "BLE"}
    for event in events:
        assert event["event_type"] == DEVICE_DETECTED
        assert re.fullmatch(r"[0-9a-f]{20}", event["device_key"])
        assert set(event) == {
            "event_type",
            "device_key",
            "technology",
            "radio_type",
            "detection_category",
            "vendor_name",
            "rssi",
            "observed_at",
        }
        assert event["observed_at"] is not None
    assert next(e for e in events if e["technology"] == "WIFI")["rssi"] == -58
    text = str(events)
    for personal in ("AA:BB", "test-network", "54.5", "North gate"):
        assert personal not in text


def test_the_mqtt_entities_follow_the_real_receiver(tmp_path):
    """The bridge's poller against the real service: down, up, an upload, down.

    This is the check that the receiver's status carries every number the
    entities are built from. If the receiver renamed or dropped one, the
    poller would report the receiver as offline, and this test would say why.
    """
    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def scenario():
        admin = ReceiverAdmin(str(config.admin.socket))
        published = Published()
        monitor = ReceiverMonitor(admin, published)
        await monitor.poll_once()  # nothing is listening yet
        service = Service(config)
        await service.start()
        try:
            await monitor.poll_once()
            issued = await admin.add("North gate")
            url = f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}"
            headers = {**bearer(issued["token"]), "Content-Type": "text/csv"}
            async with (
                aiohttp.ClientSession() as session,
                session.post(url, data=CSV_UPLOAD, headers=headers) as response,
            ):
                assert response.status == 200
            await monitor.poll_once()
            await monitor.poll_once()  # no change: nothing more is published
            await service.receiver.purge_expired()
            await monitor.poll_once()
        finally:
            await service.stop()
        await monitor.poll_once()
        return published.messages, issued

    try:
        messages, issued = run(scenario())
    finally:
        cleanup(root)

    assert [kind for kind, _ in messages] == [
        "available",
        "available",
        "state",
        # Off by default: the event entity is withdrawn, never offered.
        "events_entity",
        "state",
        "state",
        "available",
    ]
    assert ("events_entity", False) in messages
    assert [value for kind, value in messages if kind == "available"] == [False, True, False]
    empty, after_upload, after_retention = (value for kind, value in messages if kind == "state")
    # Retention has run and finished: the one thing that changed is that the
    # receiver now says so.
    assert after_retention == {**after_upload, PROBLEM_KEY: 0}
    assert empty == {
        "uploads": 0,
        "observations": 0,
        "nodes": 0,
        "archive_bytes": 0,
        "archive_used_percent": 0.0,
        "quarantined": 0,
        "integrity_warnings": 0,
        "accepted_since_start": 0,
        "open_findings": 0,
        "open_findings_high": 0,
        # No retention run yet in this process: unknown, not "no problem".
        PROBLEM_KEY: None,
    }
    assert set(after_upload) == {spec.key for spec in SENSORS} | {PROBLEM_KEY}
    assert (after_upload["uploads"], after_upload["observations"], after_upload["nodes"]) == (
        1,
        2,
        1,
    )
    assert after_upload["accepted_since_start"] == 1
    assert after_upload["archive_bytes"] > 0
    assert 0.0 <= after_upload["archive_used_percent"] <= 100.0
    # Numbers only: not the node's name, its id or its credential.
    text = str(messages)
    assert "North gate" not in text
    assert issued["source_id"] not in text and issued["token"] not in text
    assert all(
        value is None or type(value) in (int, float)
        for kind, state in messages
        if kind == "state"
        for value in state.values()
    )


def test_the_ui_and_the_receiver_agree_on_limits_and_formats():
    assert receiver_admin.MAX_NAME_LENGTH == security.MAX_SOURCE_NAME_LENGTH
    assert receiver_admin.MAX_QUOTA_PER_HOUR == security.MAX_SOURCE_QUOTA_PER_HOUR
    assert receiver_admin._SOURCE_ID.pattern == receiver_api._SOURCE_ID.pattern
    # The UI refuses a create or rotate answer whose token does not look like
    # one: every token the receiver can issue must look like one.
    for _ in range(200):
        assert receiver_admin._TOKEN.fullmatch(security.generate_token())
    # A request the UI lets through fits the receiver's own body limit.
    assert receiver_admin.MAX_NAME_LENGTH * 4 + 256 < receiver_api._MAX_BODY_BYTES


def test_an_index_of_a_newer_release_is_explained_on_the_page(tmp_path):
    """From the real receiver to what the interface shows, for a file it left alone."""
    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def once(body):
        service = Service(config)
        await service.start()
        try:
            return await body(ReceiverAdmin(str(config.admin.socket)))
        finally:
            await service.stop()

    async def register(admin):
        await admin.add("North gate")

    async def ask(admin):
        monitor = ReceiverMonitor(admin, Published())
        await monitor.poll_once()
        (finding,) = monitor.findings
        assert f"version 99, and this release knows {DB_SCHEMA_VERSION}" in finding.problem
        assert monitor.available is False
        ui = TestClient(TestServer(build_app(StubRunner(), (), admin)))
        await ui.start_server()
        try:
            async with ui.get("/app/api/receiver") as resp:
                status, page = await _json(resp)
            assert status == 200 and page["reachable"] is True
            assert page["status"]["index_version"] == 99 and "uploads" not in page["status"]
            assert [node["name"] for node in page["sources"]] == ["North gate"]
            async with ui.get("/app/api/data/uploads") as resp:
                assert await _json(resp) == (502, {"error": DATA_FROM_NEWER_RELEASE})
            new = {"name": "two"}
            async with ui.post("/app/api/receiver/nodes", json=new, headers=WRITE) as resp:
                assert await _json(resp) == (502, {"error": DATA_FROM_NEWER_RELEASE})
        finally:
            await ui.close()

    try:
        run(once(register))
        with sqlite3.connect(config.storage.data_dir / "wardrive.sqlite3") as db:
            db.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
        db.close()
        run(once(ask))
    finally:
        cleanup(root)


def test_both_programs_have_the_same_words_for_what_stops_an_upload():
    assert errors.NEWER_DATA.code == DATA_FROM_NEWER_RELEASE
    assert receiver_admin.STORED_PARTS == (state.INDEX, state.NODES, state.SEARCHES, state.LOOKUPS)
    refusals = {item.code for item in vars(errors).values() if isinstance(item, errors.Refusal)}
    assert refusals | {"no"} == receiver_diagnostics.REFUSALS
    # One goes to a node only, for an upload.
    assert refusals - {errors.ARCHIVE_QUOTA_EXCEEDED.code} <= receiver_admin._KNOWN_ERRORS
    for name in (
        "INDEX_DAMAGED",
        "INDEX_BEING_REBUILT",
        "NOT_ENOUGH_DISK_SPACE",
        "ARCHIVE_QUOTA_EXCEEDED",
    ):
        assert getattr(receiver_errors, name) == getattr(errors, name).code


def test_the_ui_knows_every_refusal_the_receiver_can_send_it():
    """A new error code in the receiver must be added to the UI's list.

    An unknown code is shown as a generic refusal, so nothing breaks; this is
    what stops the list going stale without anyone deciding that.
    """
    source = "".join(
        (SERVICE_SOURCES / name).read_text(encoding="utf-8") for name in ("admin.py", "receiver.py")
    )
    sent = set(re.findall(r'(?:AdminError|_fail)\(\s*\d+,\s*"([a-z_]+)"', source))
    assert {"invalid_name", "source_not_found", "state_not_written"} <= sent
    # Refusals the UI's own checks make unreachable: it sends well-formed JSON
    # with known fields only.
    unreachable = {"invalid_json", "unknown_field"}
    assert sent - unreachable <= receiver_admin._KNOWN_ERRORS
    # Refusals raised by the credential registry rather than the API layer.
    assert {"maximum_sources"} <= receiver_admin._KNOWN_ERRORS


def test_a_file_added_on_the_page_is_an_upload_like_any_other(tmp_path):
    async def body(ui, _upload):
        async def add(payload, content_type="application/octet-stream", headers=WRITE):
            async with ui.post(
                "/app/api/data/uploads",
                data=payload,
                headers={**headers, "Content-Type": content_type},
            ) as resp:
                return await _json(resp)

        status, added = await add(CSV_UPLOAD)
        assert (status, added["status"], added["records"]) == (201, "accepted", 2)
        # The same file again is no second drive.
        status, again = await add(CSV_UPLOAD)
        assert (status, again["status"], again["upload_id"]) == (
            200,
            "duplicate",
            added["upload_id"],
        )
        async with ui.get("/app/api/data/uploads") as resp:
            _, page = await _json(resp)
        assert [item["source_name"] for item in page["items"]] == ["Added in the app"]
        async with ui.get("/app/api/data/audit") as resp:
            _, trail = await _json(resp)
        assert "upload_added" in [entry["action"] for entry in trail["items"]]
        # It is nobody that could sign in, and is not listed as a node.
        async with ui.get("/app/api/receiver") as resp:
            assert (await resp.json())["sources"] == []

        # What is wrong with a file is said, and what is not a file is not taken.
        assert await add(b"hello\n") == (
            400,
            {"error": "file_refused", "reason": "unable_to_detect_payload_format"},
        )
        assert await add(b"") == (400, {"error": "empty_payload"})
        assert await add(b"x" * 5000) == (400, {"error": "payload_too_large"})
        assert (await add(CSV_UPLOAD, "text/csv"))[1] == {"error": "file_required"}
        assert (await add(CSV_UPLOAD, headers={}))[0] == 403

    _with_ui(tmp_path, body, max_payload_bytes=4096)


def test_the_page_can_tell_a_sender_which_certificate_is_this_receivers(tmp_path):
    make = (
        "openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2"
        " -subj /CN=x -keyout key.pem -out cert.pem"
    )
    subprocess.run(
        make.split(),
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    async def body(ui, _upload):
        async with ui.get("/app/api/receiver") as resp:
            told = (await resp.json())["certificate"]
        assert told["kind"] == "own"
        assert told["pem"] == (tmp_path / "cert.pem").read_text(encoding="ascii")
        key = subprocess.run(
            "openssl x509 -pubkey -noout | openssl pkey -pubin -outform der"
            " | openssl dgst -sha256 -binary | base64",
            shell=True,
            input=told["pem"],
            text=True,
            capture_output=True,
            check=True,
        )
        assert told["key_sha256"] == key.stdout.strip()

    _with_ui(
        tmp_path,
        body,
        tls_cert=tmp_path / "cert.pem",
        tls_key=tmp_path / "key.pem",
        certificate="own",
    )


def test_the_ways_to_check_the_certificate_are_as_documented(tmp_path):
    """docs/receiver-upload.md has these two for a node that is given the certificate."""
    for name in ("right", "wrong"):
        make = (
            "openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2"
            f" -subj /CN=x -addext basicConstraints=critical,CA:FALSE"
            f" -keyout {name}.key -out {name}.pem"
        )
        subprocess.run(make.split(), cwd=tmp_path, check=True, capture_output=True)
    config = make_config(
        tmp_path, tls_cert=tmp_path / "right.pem", tls_key=tmp_path / "right.key", certificate="own"
    )
    root = short_directory()
    config = replace(config, admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def scenario():
        service = Service(config)
        await service.start()
        url = f"https://127.0.0.1:{service.ingest_port}{INGEST_PATH}"
        try:
            for name, answer in (("right", 401), ("wrong", None)):
                context = ssl.create_default_context(cafile=tmp_path / f"{name}.pem")
                context.check_hostname = False
                async with aiohttp.ClientSession() as session:
                    try:
                        async with session.get(url, ssl=context) as response:
                            assert response.status == answer
                    except aiohttp.ClientConnectorCertificateError:
                        assert answer is None
                if shutil.which("curl"):
                    pin = certificate.describe(tmp_path / f"{name}.pem", "own")["key_sha256"]
                    process = await asyncio.create_subprocess_exec(
                        *("curl", "--silent", "--noproxy", "127.0.0.1", "--output", "/dev/null"),
                        *("--write-out", "%{http_code}", "--insecure"),
                        *("--pinnedpubkey", f"sha256//{pin}", url),
                        stdout=subprocess.PIPE,
                    )
                    code, _ = await process.communicate()
                    # 90 is curl's word for another key than the pinned one.
                    assert (process.returncode, code) == ((0, b"401") if answer else (90, b"000"))
        finally:
            await service.stop()

    try:
        run(scenario())
    finally:
        cleanup(root)


def test_what_the_bridge_keeps_is_an_upload_like_any_other(tmp_path):
    """Its client against the real receiver: stored once, and refused with a reason."""

    async def body(client, receiver):
        socket = str(receiver.config.admin.socket)
        runner = web.AppRunner(receiver_api.build_admin_app(receiver))
        await runner.setup()
        await web.UnixSite(runner, socket).start()
        keep = partial(ReceiverAdmin(socket).keep, kind="board", one="d_1", session="s" * 32)
        line = {"t": "wifi", "mac": "02:00:00:00:00:01", "rssi": -50}
        try:
            assert await keep(name="Garage\n", number=0, lines=[line, line]) == 1
            assert await keep(name="Garage", number=0, lines=[line, line]) == 0
            with pytest.raises(ReceiverError) as refused:
                await keep(name="Garage", number=7, lines=[line])
            assert refused.value.status == 409
            with pytest.raises(ReceiverError) as refused:
                await keep(name="Garage", number=1, lines=[line] * 501)
            assert (refused.value.status, refused.value.code) == (400, "invalid_batch")
            await receiver.begin_backup()
            with pytest.raises(ReceiverError) as refused:
                await keep(name="Garage", number=1, lines=[line])
            assert refused.value.status >= 500
            receiver.end_backup()
            await receiver.live.tidy(everything=True)
            (upload,) = receiver.database.list_uploads_sync()["items"]
            assert (upload["source_name"], upload["record_count"]) == ("Garage", 1)
        finally:
            await runner.cleanup()

    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "admin.sock"))
    try:
        run(with_ingest(config, body))
    finally:
        cleanup(root)


@pytest.mark.parametrize("cut", [0, 1, 40, 200])
def test_half_a_certificate_says_nothing(tmp_path, cut):
    der = bytes.fromhex("3082") + bytes(cut)
    with pytest.raises(ValueError):
        certificate.public_key(der)
    (tmp_path / "x.pem").write_text("no certificate", encoding="ascii")
    assert certificate.describe(tmp_path / "x.pem", "own") is None
    assert certificate.describe(tmp_path / "missing.pem", "own") is None
