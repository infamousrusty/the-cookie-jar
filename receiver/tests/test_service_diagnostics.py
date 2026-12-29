"""Support diagnostics: a document safe to attach to a public bug report.

The property under test is a negative one, so it is tested with canaries: a
node with a distinctive name uploads a capture whose address, network name,
position and type are all distinctive, from a data directory with a
distinctive path, and then nothing distinctive may appear anywhere in the
document. The shape is pinned exactly as well, so that a new field is a
decision someone made here and not something that came along.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import cleanup, make_config, run, short_directory  # noqa: E402

from biscuit_bridge import receiver_diagnostics  # noqa: E402
from biscuit_bridge.access import WRITE_HEADER  # noqa: E402
from biscuit_bridge.receiver_admin import ReceiverAdmin  # noqa: E402
from biscuit_bridge.webui import build_app  # noqa: E402
from wardrive_receiver.schema import DB_SCHEMA_VERSION  # noqa: E402
from wardrive_receiver.service import cli, diagnostics  # noqa: E402
from wardrive_receiver.service.admin import build_admin_app  # noqa: E402
from wardrive_receiver.service.receiver import Receiver  # noqa: E402
from wardrive_receiver.service.server import Service  # noqa: E402
from wardrive_receiver.service.settings import AdminConfig  # noqa: E402

NODE_NAME = "Canary Node Zebra"
CANARY_MAC = "C0:FF:EE:C0:FF:EE"
CANARY_SSID = "canary-ssid-quokka"
CANARY_TYPE = "CANARYRADIO"
CANARY_LATITUDE = "54.987651"
CANARY_LONGITUDE = "-1.234567"
CANARY_UPLOAD = (
    "WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
    "MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
    f"{CANARY_MAC},{CANARY_SSID},WIFI,2026-10-12 00:01:00,"
    f"{CANARY_LATITUDE},{CANARY_LONGITUDE},-58,8\n"
    f"10:20:30:40:50:60,unnamed,{CANARY_TYPE},2026-10-12 00:01:01,,,-83,\n"
).encode()

TOP_LEVEL = {
    "schema",
    "generated_at",
    "versions",
    "listener",
    "storage",
    "events",
    "process",
    "nodes",
    "newer_data",
    "retention",
    "index",
    "quarantine",
    "files",
    "unavailable",
    "audited",
}


async def _with_receiver(config, body):
    receiver = Receiver(config)
    await receiver.start()
    client = TestClient(TestServer(build_admin_app(receiver)))
    await client.start_server()
    try:
        return await body(client, receiver)
    finally:
        await client.close()
        await receiver.stop()


async def _store_canary(receiver) -> tuple[str, str]:
    source_id, token = await receiver.add_source(NODE_NAME)
    await receiver.accept(
        token=token,
        source=receiver.authenticate(token),
        payload=CANARY_UPLOAD,
        content_type="text/csv",
        idempotency_key="canary-key-1",
    )
    return source_id, token


async def _document(client) -> dict:
    async with client.get("/v1/diagnostics") as response:
        assert response.status == 200
        assert response.headers["Cache-Control"] == "no-store"
        return await response.json()


def _files(root: Path) -> set[str]:
    return {str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()}


# -- what is in it, and what is not --------------------------------------------


def test_nothing_from_an_upload_a_node_or_the_host_is_in_the_document(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        source_id, token = await _store_canary(receiver)
        await receiver.purge_expired()
        return await _document(client), source_id, token

    document, source_id, token = run(_with_receiver(config, body))
    text = json.dumps(document)

    # The capture was really stored: the counts say so.
    assert document["index"] == {"uploads": 1, "observations": 2, "integrity_warnings": 0}
    assert document["nodes"] == {"registered": 1, "enabled": 1}

    for canary in (
        CANARY_MAC,
        CANARY_MAC.lower(),
        CANARY_MAC.replace(":", ""),
        CANARY_SSID,
        CANARY_TYPE,
        CANARY_LATITUDE,
        CANARY_LONGITUDE,
        "54.98",
        NODE_NAME,
        "Canary",
        source_id,
        token,
        "canary-key-1",
    ):
        assert canary not in text, f"{canary!r} is in the diagnostics"
    # Nothing that locates the machine: no path, and no address or host name.
    assert str(tmp_path) not in text and tmp_path.name not in text
    assert "/" not in text.replace("+00:00", "")
    assert "127.0.0.1" not in text and "sqlite3" not in text


def test_the_shape_is_exactly_this(tmp_path):
    """Adding a field means editing this test: that is the review step."""
    config = make_config(tmp_path)

    async def body(client, receiver):
        await _store_canary(receiver)
        await receiver.purge_expired()
        return await _document(client)

    document = run(_with_receiver(config, body))
    assert set(document) == TOP_LEVEL
    assert document["schema"] == diagnostics.SCHEMA == 1
    assert set(document["versions"]) == {
        "python",
        "implementation",
        "aiohttp",
        "sqlite",
        "index_schema",
        "machine",
    }
    assert document["versions"]["index_schema"] == str(DB_SCHEMA_VERSION)
    assert document["versions"]["sqlite"] == sqlite3.sqlite_version
    assert document["versions"]["aiohttp"] == aiohttp.__version__
    assert document["listener"] == {
        "bind": "loopback",
        "port": 0,
        "tls": False,
        "require_https": False,
        "trusted_proxies": 0,
        "max_payload_bytes": config.ingest.max_payload_bytes,
        "max_concurrent": config.ingest.max_concurrent,
        "aggregate_per_minute": config.ingest.aggregate_per_minute,
        "body_timeout_seconds": config.ingest.body_timeout,
    }
    assert document["storage"] == {
        "max_archive_bytes": config.storage.max_archive_bytes,
        "min_free_bytes": config.storage.min_free_bytes,
        "retention_days": 14,
        "remember_devices_days": 0,
        "quarantine_days": 14,
    }
    assert document["events"] == {
        "first_seen": False,
        "max_per_upload": 20,
        "home_assistant_details": False,
    }
    assert set(document["process"]) == {
        "uptime_seconds",
        "accepted_since_start",
        "replayed_since_start",
        "archive_bytes",
        "free_bytes",
        "refusing_uploads",
    }
    assert document["process"]["accepted_since_start"] == 1
    assert document["process"]["archive_bytes"] > 0
    assert document["process"]["free_bytes"] > 0
    assert document["process"]["refusing_uploads"] == "no"
    assert document["newer_data"] == {"index": 0, "nodes": 0, "searches": 0, "lookups": 0}
    assert set(document["retention"]) == {
        "ran_at",
        "cutoff",
        "complete",
        "uploads_purged",
        "bytes_freed",
        "quarantine_expired",
    }
    assert document["retention"]["complete"] is True
    assert document["quarantine"] == {"entries": 0, "bytes": 0}
    assert set(document["files"]) == {"index_bytes", "index_wal_bytes"}
    assert document["files"]["index_bytes"] > 0
    assert document["unavailable"] == []
    assert document["audited"] is True


def test_before_any_retention_run_the_document_says_none_has_happened(tmp_path):
    async def body(client, _receiver):
        return await _document(client)

    document = run(_with_receiver(make_config(tmp_path), body))
    assert document["retention"] is None
    assert document["nodes"] == {"registered": 0, "enabled": 0}


RETENTION_FIELDS = {
    "ran_at",
    "cutoff",
    "complete",
    "uploads_purged",
    "bytes_freed",
    "quarantine_expired",
}


def test_a_retention_run_is_reported_by_these_six_values_and_no_others(tmp_path):
    """The run summary is projected field by field, not passed on.

    Whatever the retention code adds to its own summary later (a path it
    worked on, a note) must not reach the document through this section.
    """

    async def body(client, receiver):
        async with client.post("/v1/retention/run") as response:
            assert response.status == 200
        ran = dict(receiver._last_purge)
        receiver._last_purge = {
            **ran,
            "path": str(tmp_path / "archive"),
            "note": CANARY_SSID,
        }
        return ran, await _document(client)

    ran, document = run(_with_receiver(make_config(tmp_path), body))
    assert set(document["retention"]) == RETENTION_FIELDS
    assert document["retention"] == {field: ran[field] for field in RETENTION_FIELDS}
    assert document["retention"]["complete"] is True
    text = json.dumps(document)
    assert CANARY_SSID not in text
    assert str(tmp_path) not in text


@pytest.mark.parametrize(
    ("recorded", "reported"),
    [(True, True), (False, False), (1, False), ("yes", False), (None, False)],
)
def test_a_retention_run_counts_as_complete_only_when_it_said_so(recorded, reported):
    """An unfinished run must never read as finished: that hides kept data."""
    summary = diagnostics.retention(
        {
            "ran_at": "2026-12-15T10:00:00+00:00",
            "cutoff": "2026-11-15T10:00:00+00:00",
            "complete": recorded,
            "uploads_purged": 3,
            "bytes_freed": 4096,
            "quarantine_expired": 1,
        }
    )
    assert summary is not None
    assert summary["complete"] is reported
    assert summary["uploads_purged"] == 3
    assert summary["bytes_freed"] == 4096
    assert summary["quarantine_expired"] == 1


def test_a_suspended_node_is_counted_as_registered_but_not_enabled(tmp_path):
    async def body(client, receiver):
        source_id, _ = await receiver.add_source("one")
        await receiver.add_source("two")
        await receiver.update_source(source_id, quota_per_hour=None, enabled=False)
        return await _document(client)

    assert run(_with_receiver(make_config(tmp_path), body))["nodes"] == {
        "registered": 2,
        "enabled": 1,
    }


def test_the_listener_settings_are_reported_without_any_address(tmp_path):
    config = make_config(tmp_path)
    config = replace(
        config,
        ingest=replace(
            config.ingest,
            host="192.0.2.77",
            port=8443,
            tls_cert=Path("/ssl/canary-cert.pem"),
            tls_key=Path("/ssl/canary-key.pem"),
            require_https=True,
            trusted_proxies=tuple(
                ipaddress.ip_network(net) for net in ("198.51.100.0/24", "2001:db8::/48")
            ),
        ),
    )
    described = diagnostics.configuration(config)
    assert described["listener"]["bind"] == "one_address"
    assert described["listener"]["tls"] is True
    assert described["listener"]["require_https"] is True
    assert described["listener"]["trusted_proxies"] == 2
    text = json.dumps(described)
    for hidden in ("192.0.2", "198.51.100", "2001:db8", "canary", "/ssl"):
        assert hidden not in text


@pytest.mark.parametrize(
    ("host", "scope"),
    [
        ("127.0.0.1", "loopback"),
        ("127.8.9.10", "loopback"),
        ("::1", "loopback"),
        ("localhost", "loopback"),
        ("LOCALHOST", "loopback"),
        ("0.0.0.0", "all_interfaces"),
        ("::", "all_interfaces"),
        ("192.0.2.77", "one_address"),
        ("2001:db8::1", "one_address"),
        ("receiver.example.org", "named_host"),
        ("", "named_host"),
    ],
)
def test_where_the_listener_is_bound_is_a_kind_not_an_address(host, scope):
    assert diagnostics.bind_scope(host) == scope


def test_tls_is_reported_only_when_both_halves_are_configured(tmp_path):
    config = make_config(tmp_path)
    half = replace(config, ingest=replace(config.ingest, tls_cert=Path("/ssl/c.pem")))
    assert diagnostics.configuration(half)["listener"]["tls"] is False


# -- never stored, always recorded ---------------------------------------------


def test_making_a_document_leaves_no_file_behind(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        await _store_canary(receiver)
        before = _files(tmp_path)
        for _ in range(3):
            await _document(client)
        return before, _files(tmp_path)

    before, after = run(_with_receiver(config, body))
    # The audit rows went into the index that was already there; no bundle,
    # no copy, no temporary file.
    assert after == before
    assert not [name for name in after if "diagnostic" in name.lower()]


def test_every_document_made_is_in_the_audit_trail(tmp_path):
    config = make_config(tmp_path)

    async def body(client, receiver):
        await _document(client)
        await _document(client)
        return receiver.database.audit_log_sync()

    log = run(_with_receiver(config, body))
    made = [row for row in log["items"] if row["action"] == "diagnostics_created"]
    assert len(made) == 2
    assert made[0]["target_type"] == "service"
    assert made[0]["target_id"] == "support_diagnostics"
    assert json.loads(made[0]["details_json"]) == {"schema": 1, "unavailable": []}


# -- a service that is unwell ----------------------------------------------------


def test_a_damaged_index_still_yields_a_document_that_says_what_is_missing(
    tmp_path, monkeypatch, caplog
):
    config = make_config(tmp_path)

    async def body(client, receiver):
        await _store_canary(receiver)

        def broken(*_args, **_kwargs):
            raise sqlite3.DatabaseError(f"database disk image is malformed: {tmp_path}/secret")

        monkeypatch.setattr(receiver.database, "stats_sync", broken)
        monkeypatch.setattr(receiver.database, "audit_action_sync", broken)
        return await _document(client)

    document = run(_with_receiver(config, body))
    assert set(document) == TOP_LEVEL
    assert document["index"] is None
    assert document["unavailable"] == ["index"]
    # It could not be recorded, and says so instead of claiming it was.
    assert document["audited"] is False
    # Everything that does not need the index is still there.
    assert document["nodes"] == {"registered": 1, "enabled": 1}
    assert document["quarantine"] == {"entries": 0, "bytes": 0}
    assert document["files"]["index_bytes"] > 0
    # The error's own text (which here carries a path) is in neither the
    # document nor the log: only its class.
    assert "secret" not in json.dumps(document) and "malformed" not in json.dumps(document)
    assert "secret" not in caplog.text and "malformed" not in caplog.text
    assert "diagnostics: index could not be read (DatabaseError)" in caplog.text
    assert "audit row not written: action=diagnostics_created target=" in caplog.text


def test_an_unreadable_archive_is_reported_and_the_rest_is_kept(tmp_path, monkeypatch):
    config = make_config(tmp_path)

    async def body(client, receiver):
        def denied():
            raise PermissionError(13, "Permission denied", str(tmp_path / "archive"))

        monkeypatch.setattr(receiver._archive, "quarantine_summary_sync", denied)
        monkeypatch.setattr(
            diagnostics, "file_sizes", lambda _path: (_ for _ in ()).throw(OSError(5, "I/O error"))
        )
        return await _document(client)

    document = run(_with_receiver(config, body))
    assert document["unavailable"] == ["quarantine", "files"]
    assert document["quarantine"] is None and document["files"] is None
    assert document["index"] == {"uploads": 0, "observations": 0, "integrity_warnings": 0}
    assert document["audited"] is True
    assert str(tmp_path) not in json.dumps(document)


def test_a_defect_is_not_dressed_up_as_an_unavailable_part(tmp_path, monkeypatch):
    """Only disk and index failures are expected; anything else is a bug to see."""
    config = make_config(tmp_path)

    async def body(client, receiver):
        monkeypatch.setattr(
            receiver.database, "stats_sync", lambda *_a: (_ for _ in ()).throw(KeyError("uploads"))
        )
        async with client.get("/v1/diagnostics") as response:
            return response.status

    assert run(_with_receiver(config, body)) == 500


def test_an_index_file_that_has_gone_counts_as_zero_bytes(tmp_path):
    assert diagnostics.file_sizes(tmp_path / "absent.sqlite3") == {
        "index_bytes": 0,
        "index_wal_bytes": 0,
    }


def test_the_index_and_its_write_ahead_log_are_measured_separately(tmp_path):
    index = tmp_path / "index.sqlite3"
    index.write_bytes(b"i" * 4096)
    (tmp_path / "index.sqlite3-wal").write_bytes(b"w" * 123)
    assert diagnostics.file_sizes(index) == {
        "index_bytes": 4096,
        "index_wal_bytes": 123,
    }


def test_a_missing_package_version_is_null_not_an_error():
    assert diagnostics._package_version("no-such-distribution-here") is None


# -- through the admin UI, against the real service ---------------------------------


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}


def test_the_admin_ui_passes_the_real_document_on_whole_and_adds_nothing(tmp_path):
    """The two allow-lists agree.

    The UI rebuilds the document from its own list of fields and their kinds.
    If the receiver gained a field the UI did not know, or changed the form of
    one, the UI would drop it or blank it: this is where that shows.
    """
    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def scenario():
        service = Service(config)
        await service.start()
        admin = ReceiverAdmin(str(config.admin.socket))
        ui = TestClient(TestServer(build_app(StubRunner(), (), admin)))
        await ui.start_server()
        try:
            source_id, token = await _store_canary(service.receiver)
            await service.receiver.purge_expired()
            direct = await service.receiver.diagnostics()
            async with ui.post(
                "/app/api/receiver/diagnostics", headers={WRITE_HEADER: "1"}
            ) as response:
                assert response.status == 200
                downloaded, text = await response.json(), await response.text()
            return direct, downloaded, text, source_id, token
        finally:
            await ui.close()
            await service.stop()

    try:
        direct, downloaded, text, source_id, token = run(scenario())
    finally:
        cleanup(root)

    received = downloaded["receiver"]
    # Nothing was blanked: every value the receiver sent is of the kind the UI
    # expects, down to the form of each version and timestamp.
    assert all(value is not None for value in received.values())
    for section in receiver_diagnostics.SECTIONS:
        assert all(value is not None for value in received[section].values()), section
    # And nothing was dropped or added. The two documents were made a moment
    # apart, so the clock-dependent values are set aside first.
    for document in (direct, received):
        document.pop("generated_at")
        document["process"].pop("uptime_seconds")
        document["process"].pop("free_bytes")
        document["files"].pop("index_wal_bytes")
    assert received == json.loads(json.dumps(direct))
    assert set(downloaded) == {"kind", "app_version", "connection", "supervisor", "receiver"}
    # The bridge's own part names the broker link's kind only: no address.
    assert set(downloaded["connection"]) == {"profile", "tier", "shared_account"}
    for canary in (CANARY_MAC, CANARY_SSID, CANARY_TYPE, NODE_NAME, source_id, token):
        assert canary not in text
    assert str(tmp_path) not in text and str(root) not in text


def test_every_download_through_the_ui_is_in_the_receivers_audit_trail(tmp_path):
    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def scenario():
        service = Service(config)
        await service.start()
        ui = TestClient(
            TestServer(build_app(StubRunner(), (), ReceiverAdmin(str(config.admin.socket))))
        )
        await ui.start_server()
        try:
            # Refused: no proof of same origin. Nothing is made, nothing recorded.
            async with ui.post("/app/api/receiver/diagnostics") as response:
                assert response.status == 403
            async with ui.post(
                "/app/api/receiver/diagnostics", headers={WRITE_HEADER: "1"}
            ) as response:
                assert response.status == 200
            return service.receiver.database.audit_log_sync()
        finally:
            await ui.close()
            await service.stop()

    try:
        log = run(scenario())
    finally:
        cleanup(root)
    assert [row["action"] for row in log["items"]].count("diagnostics_created") == 1


# -- the command line -------------------------------------------------------------


def test_the_command_line_prints_the_document(tmp_path, capsys):
    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def scenario():
        service = Service(config)
        await service.start()
        try:
            await _store_canary(service.receiver)
            capsys.readouterr()
            code = await asyncio.to_thread(
                cli.main, ["diagnostics", "--socket", str(config.admin.socket)]
            )
            return code, capsys.readouterr()
        finally:
            await service.stop()

    try:
        code, captured = run(scenario())
    finally:
        cleanup(root)
    assert code == 0 and captured.err == ""
    document = json.loads(captured.out)
    assert set(document) == TOP_LEVEL
    assert document["index"]["uploads"] == 1
    assert NODE_NAME not in captured.out and CANARY_SSID not in captured.out
    assert str(root) not in captured.out
