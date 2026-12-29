"""The indexed-data routes of the admin socket (``service/data_api.py``).

Each test drives the real admin application in front of a real, started
receiver, with uploads accepted through the receiver's own ingest path, so the
archive, the index and the audit trail are the ones production writes.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import CSV_UPLOAD, STREAM_UPLOAD, make_config, run  # noqa: E402

from wardrive_receiver.schema import DB_SCHEMA_VERSION  # noqa: E402
from wardrive_receiver.service import data_api  # noqa: E402
from wardrive_receiver.service.admin import build_admin_app  # noqa: E402
from wardrive_receiver.service.archive import ArchiveStore  # noqa: E402
from wardrive_receiver.service.receiver import Receiver  # noqa: E402

ACTOR = "0123456789abcdef0123456789abcdef"
AS_ACTOR = {data_api.ACTOR_HEADER: ACTOR}


async def _upload(receiver: Receiver, payload: bytes = CSV_UPLOAD, content_type: str = "text/csv"):
    source_id, token = await receiver.add_source("Node North")
    source = receiver.authenticate(token)
    assert source is not None and source.source_id == source_id
    return await receiver.accept(
        token=token, source=source, payload=payload, content_type=content_type, idempotency_key=None
    )


def _with_data(tmp_path: Path, body):
    config = make_config(tmp_path)

    async def scenario():
        receiver = Receiver(config)
        await receiver.start()
        client = TestClient(TestServer(build_admin_app(receiver)))
        await client.start_server()
        try:
            return await body(client, receiver)
        finally:
            await client.close()
            await receiver.stop()

    return run(scenario())


async def _json(response, status: int = 200):
    assert response.status == status, await response.text()
    return await response.json()


# -- reading ------------------------------------------------------------------


def test_stats_summarise_the_index_without_internal_paths(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        response = await client.get("/v1/data/stats")
        stats = await _json(response)
        assert response.headers["Cache-Control"] == "no-store"
        assert stats["uploads"] == 1
        assert stats["observations"] == 2
        assert stats["mapped_observations"] == 1
        assert stats["archive_bytes"] == receiver.archive_bytes > 0
        assert stats["latest_upload"]["upload_id"] == accepted.upload_id
        assert set(stats["latest_upload"]) == {"upload_id", "received_at", "record_count", "format"}
        assert sum(stats["radio_types"].values()) == 2
        assert stats["retention_days"] == receiver.config.storage.retention_days
        assert "incoming" not in json.dumps(stats)
        assert (await client.get("/v1/data/stats?x=1")).status == 400

    _with_data(tmp_path, body)


def test_uploads_list_and_detail_never_expose_the_archive_path(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        listing = await _json(await client.get("/v1/data/uploads?page=1&page_size=10"))
        assert listing["total"] == 1 and listing["pages"] == 1
        (item,) = listing["items"]
        assert item["upload_id"] == accepted.upload_id
        assert item["source_name"] == "Node North"
        assert set(item) == set(data_api.UPLOAD_FIELDS)
        detail = await _json(await client.get(f"/v1/data/uploads/{accepted.upload_id}"))
        assert detail["sha256"] == accepted.sha256
        assert isinstance(detail["source_metadata"], dict)
        assert "archive_relative_path" not in detail
        assert "incoming/" not in json.dumps([listing, detail])

        searched = await _json(await client.get("/v1/data/uploads?query=Node"))
        assert searched["total"] == 1
        assert (await _json(await client.get("/v1/data/uploads?query=nothing")))["total"] == 0
        assert (await client.get(f"/v1/data/uploads/{'0' * 32}")).status == 404
        assert (await client.get("/v1/data/uploads/..%2f..%2fetc")).status == 404
        assert (await client.get("/v1/data/uploads?page_size=101")).status == 400
        assert (await client.get("/v1/data/uploads?page=0")).status == 400

    _with_data(tmp_path, body)


def test_observation_filters_are_typed_and_bounded(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        everything = await _json(await client.get("/v1/data/observations"))
        assert everything["total"] == 2
        with_gps = await _json(await client.get("/v1/data/observations?has_gps=1"))
        assert with_gps["total"] == 1
        assert with_gps["items"][0]["latitude"] == pytest.approx(54.5)
        by_text = await _json(await client.get("/v1/data/observations?query=test-network"))
        assert by_text["total"] == 1
        by_upload = await _json(
            await client.get(f"/v1/data/observations?upload_id={accepted.upload_id}")
        )
        assert by_upload["total"] == 2
        strong = await _json(await client.get("/v1/data/observations?min_rssi=-60&max_rssi=0"))
        assert strong["total"] == 1
        dated = await _json(
            await client.get("/v1/data/observations?since=2026-10-12&until=2026-10-12T23:59:59")
        )
        assert dated["total"] == 2
        reviewed = await _json(await client.get("/v1/data/observations?review_status=new"))
        assert reviewed["total"] == 2
        assert (await _json(await client.get("/v1/data/observations?radio_type=all")))["total"] == 2

        refused = {
            "unknown": "/v1/data/observations?colour=red",
            "repeated": "/v1/data/observations?page=1&page=2",
            "page size": "/v1/data/observations?page_size=101",
            "rssi text": "/v1/data/observations?min_rssi=loud",
            "rssi range": "/v1/data/observations?min_rssi=-500",
            "rssi order": "/v1/data/observations?min_rssi=-10&max_rssi=-90",
            "date": "/v1/data/observations?since=2026-13-40",
            "datetime": "/v1/data/observations?until=yesterday",
            "label": "/v1/data/observations?radio_type=wifi;drop",
            "upload": "/v1/data/observations?upload_id=xyz",
            "review": "/v1/data/observations?review_status=deleted",
            "gps": "/v1/data/observations?has_gps=maybe",
            "control": "/v1/data/observations?query=a%00b",
            "long": "/v1/data/observations?query=" + "a" * 101,
        }
        for reason, path in refused.items():
            response = await client.get(path)
            assert response.status == 400, reason
            assert set(await response.json()) == {"error"}, reason

    _with_data(tmp_path, body)


def test_observation_detail_carries_the_original_row(tmp_path):
    async def body(client, receiver):
        await _upload(receiver)
        listing = await _json(await client.get("/v1/data/observations?has_gps=1"))
        observation_id = listing["items"][0]["id"]
        detail = await _json(await client.get(f"/v1/data/observations/{observation_id}"))
        assert detail["id"] == observation_id
        assert isinstance(detail["raw"], dict) and detail["raw"]
        assert (await client.get("/v1/data/observations/999999")).status == 404
        assert (await client.get("/v1/data/observations/0")).status == 404
        assert (await client.get("/v1/data/observations/1e3")).status == 404
        assert (await client.get(f"/v1/data/observations/{2**63}")).status == 404

    _with_data(tmp_path, body)


# -- annotating ---------------------------------------------------------------


def test_annotation_is_validated_stored_and_audited_with_the_actor(tmp_path):
    async def body(client, receiver):
        await _upload(receiver)
        observation_id = (await _json(await client.get("/v1/data/observations")))["items"][0]["id"]
        path = f"/v1/data/observations/{observation_id}"
        change = {
            "note": "parked van\nsecond line",
            "review_status": "interesting",
            "map_excluded": True,
        }
        answer = await _json(await client.patch(path, json=change, headers=AS_ACTOR))
        assert answer == {"id": observation_id, "updated": True}
        stored = await _json(await client.get(path))
        assert stored["note"] == change["note"]
        assert stored["review_status"] == "interesting"
        assert stored["map_excluded"] == 1
        audit = receiver.database.audit_log_sync()["items"][0]
        assert audit["action"] == "update_observation"
        assert audit["details"]["actor"] == ACTOR
        # The note's text is never copied into the audit trail.
        assert "parked" not in json.dumps(audit)

        for bad in (
            {"note": "x", "review_status": "interesting"},
            {**change, "review_status": "gone"},
            {**change, "map_excluded": "yes"},
            {**change, "note": 5},
            {**change, "note": "bell\x07"},
            {**change, "note": "n" * 2001},
            {**change, "extra": 1},
            {**change, "upload_id": stored["upload_id"]},
            {**change, "source_row": stored["source_row"]},
        ):
            assert (await client.patch(path, json=bad)).status == 400, bad
        place = {name: stored[name] for name in ("upload_id", "source_row")}
        assert (await client.patch(path, json={**change, **place})).status == 200
        for other in ({"upload_id": "f" * 32}, {"source_row": 99}, {"source_row": [1]}):
            moved = await client.patch(path, json={**change, **place, "note": "", **other})
            assert moved.status == 409
            assert await moved.json() == {"error": "observation_changed"}
        assert (await _json(await client.get(path)))["note"] == change["note"]
        assert (await client.patch(path, data=b"[1]")).status == 400
        assert (
            await client.patch(path, json=change, headers={data_api.ACTOR_HEADER: "Robert"})
        ).status == 400
        assert (await client.patch("/v1/data/observations/999999", json=change)).status == 404

    _with_data(tmp_path, body)


# -- devices and sessions -------------------------------------------------------


def test_device_profiles_and_one_profile(tmp_path):
    async def body(client, receiver):
        await _upload(receiver)
        listing = await _json(await client.get("/v1/data/devices?page_size=10"))
        assert listing["total"] == 2
        device = next(item for item in listing["items"] if item["mac"] == "AA:BB:CC:DD:EE:FF")
        family = await _json(await client.get("/v1/data/devices?detection_category=FLOCK_FAMILY"))
        assert family["total"] == 0
        profile = await _json(
            await client.get(
                "/v1/data/devices/profile",
                params={"technology": device["technology"], "address": "aa:bb:cc:dd:ee:ff"},
            )
        )
        assert profile["summary"]["observations"] == 1
        assert len(profile["history"]) == 1
        assert (await client.get("/v1/data/devices/profile?address=AA")).status == 400
        assert (
            await client.get(
                "/v1/data/devices/profile",
                params={"technology": device["technology"], "address": "x" * 65},
            )
        ).status == 400
        assert (
            await client.get(
                "/v1/data/devices/profile", params={"technology": "WIFI", "address": "00:00"}
            )
        ).status == 404
        assert (await client.get("/v1/data/devices?technology=bad label")).status == 400

        sessions = await _json(await client.get("/v1/data/sessions?limit=5"))
        assert sessions["total"] == 1
        assert sessions["items"][0]["mapped_observations"] == 1
        assert (await client.get("/v1/data/sessions?limit=501")).status == 400

    _with_data(tmp_path, body)


# -- the original bytes -----------------------------------------------------------


def test_original_download_is_exact_opaque_and_audited(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        path = f"/v1/data/uploads/{accepted.upload_id}/original"
        response = await client.post(path, headers=AS_ACTOR)
        assert response.status == 200
        assert await response.read() == CSV_UPLOAD
        assert response.headers["Content-Type"] == "application/octet-stream"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Upload-Sha256"] == accepted.sha256
        assert response.headers["X-Upload-Format"] == accepted.payload_format
        audit = receiver.database.audit_log_sync()["items"][0]
        assert audit["action"] == "upload_downloaded"
        assert audit["target_id"] == accepted.upload_id
        assert audit["details"] == {
            "sha256": accepted.sha256,
            "bytes": len(CSV_UPLOAD),
            "actor": ACTOR,
        }
        assert (await client.post(f"/v1/data/uploads/{'f' * 32}/original")).status == 404
        # Downloading is not a read: it is not offered as a GET.
        assert (await client.get(path)).status == 405

    _with_data(tmp_path, body)


def test_original_download_is_refused_when_it_cannot_be_audited(tmp_path, monkeypatch):
    async def body(client, receiver):
        accepted = await _upload(receiver)

        def broken(*_args, **_kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(receiver.database, "audit_action_sync", broken)
        response = await client.post(f"/v1/data/uploads/{accepted.upload_id}/original")
        assert response.status == 500
        assert await response.json() == {"error": "audit_not_written"}

    _with_data(tmp_path, body)


def test_original_download_reports_a_missing_archive(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        row = receiver.database.get_upload_sync(accepted.upload_id)
        directory = receiver.config.storage.data_dir / "archive" / row["archive_relative_path"]
        for payload in directory.glob("payload.*"):
            payload.unlink()
        response = await client.post(f"/v1/data/uploads/{accepted.upload_id}/original")
        assert response.status == 410
        assert await response.json() == {"error": "archive_missing"}

    _with_data(tmp_path, body)


def test_payload_path_never_follows_a_link_or_leaves_the_archive(tmp_path):
    store = ArchiveStore(tmp_path / "archive")
    store.prepare_sync()
    day = tmp_path / "archive" / "incoming" / "2026-12-16"
    entry = day / ("a" * 32)
    entry.mkdir(parents=True)
    secret = tmp_path / "secret.txt"
    secret.write_text("not an upload")
    os.symlink(secret, entry / "payload.csv")
    relative = f"incoming/2026-12-16/{'a' * 32}"
    assert store.payload_path_sync(relative) is None
    (entry / "payload.csv").unlink()
    assert store.payload_path_sync(relative) is None
    (entry / "payload.csv").write_text("x")
    (entry / "payload.json").write_text("{}")
    assert store.payload_path_sync(relative) is None
    (entry / "payload.json").unlink()
    assert store.payload_path_sync(relative) == entry / "payload.csv"
    linked = day / ("b" * 32)
    os.symlink(entry, linked)
    assert store.payload_path_sync(f"incoming/2026-12-16/{'b' * 32}") is None
    assert store.payload_path_sync("../secret.txt") is None
    assert store.payload_path_sync("incoming") is None


# -- deleting -------------------------------------------------------------------


def test_delete_needs_confirmation_and_removes_archive_then_rows(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        kept = await _upload(receiver, STREAM_UPLOAD, "text/plain")
        before = receiver.archive_bytes
        row = receiver.database.get_upload_sync(accepted.upload_id)
        directory = receiver.config.storage.data_dir / "archive" / row["archive_relative_path"]
        path = f"/v1/data/uploads/{accepted.upload_id}"

        assert (await client.delete(path)).status == 400
        assert (await client.delete(path, json={"confirm": kept.upload_id})).status == 400
        assert (
            await client.delete(path, json={"confirm": accepted.upload_id, "x": 1})
        ).status == 400
        assert directory.exists()

        answer = await _json(
            await client.delete(path, json={"confirm": accepted.upload_id}, headers=AS_ACTOR)
        )
        assert answer == {"upload_id": accepted.upload_id, "deleted": True}
        assert not directory.exists()
        assert receiver.archive_bytes < before
        assert receiver.database.get_upload_sync(accepted.upload_id) is None
        remaining = await _json(await client.get("/v1/data/observations"))
        assert all(item["upload_id"] == kept.upload_id for item in remaining["items"])
        audit = receiver.database.audit_log_sync()["items"][0]
        assert audit["action"] == "delete_upload"
        assert audit["details"]["actor"] == ACTOR
        assert (await client.delete(path, json={"confirm": accepted.upload_id})).status == 404

    _with_data(tmp_path, body)


def test_delete_keeps_the_row_when_the_archive_will_not_go(tmp_path, monkeypatch):
    async def body(client, receiver):
        accepted = await _upload(receiver)

        def refuse(_relative):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(receiver._archive, "remove_sync", refuse)
        response = await client.delete(
            f"/v1/data/uploads/{accepted.upload_id}", json={"confirm": accepted.upload_id}
        )
        assert response.status == 500
        assert await response.json() == {"error": "archive_not_removed"}
        assert receiver.database.get_upload_sync(accepted.upload_id) is not None

    _with_data(tmp_path, body)


# -- maintenance ------------------------------------------------------------------


def test_reindex_restores_an_archived_upload_the_index_lost(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        # Drop the row but keep the archive, as a damaged or restored index would.
        assert receiver.database.delete_upload_sync(accepted.upload_id)
        assert (await _json(await client.get("/v1/data/stats")))["uploads"] == 0
        summary = await _json(await client.post("/v1/data/reindex", headers=AS_ACTOR))
        assert summary["indexed"] == 1
        assert (await _json(await client.get("/v1/data/stats")))["uploads"] == 1
        audit = receiver.database.audit_log_sync()["items"][0]
        assert audit["action"] == "reindex" and audit["details"]["actor"] == ACTOR

    _with_data(tmp_path, body)


def test_health_and_audit_listing(tmp_path):
    async def body(client, receiver):
        await _upload(receiver)
        health = await _json(await client.get("/v1/data/health"))
        assert health["integrity"]["ok"] is True
        assert health["integrity"]["check"] == "quick_check"
        assert health["integrity"]["schema_version"] == DB_SCHEMA_VERSION
        assert set(health) == {"integrity"}
        audit = await _json(await client.get("/v1/data/audit?page_size=5"))
        assert audit["total"] >= 1
        assert set(audit["items"][0]) == {
            "id",
            "created_at",
            "action",
            "target_type",
            "target_id",
            "details",
        }
        assert (await client.get("/v1/data/audit?page_size=500")).status == 400

    _with_data(tmp_path, body)


def test_an_index_failure_is_a_fixed_error_without_its_text(tmp_path, monkeypatch):
    async def body(client, receiver):
        def broken(**_kwargs):
            raise sqlite3.DatabaseError("database disk image is malformed: /data/receiver")

        monkeypatch.setattr(receiver.database, "list_uploads_sync", broken)
        response = await client.get("/v1/data/uploads")
        assert response.status == 500
        assert await response.json() == {"error": "index_error"}

    _with_data(tmp_path, body)


def test_malformed_numbers_dates_and_bodies_are_refused(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)
        for path in (
            "/v1/data/uploads?page=two",
            "/v1/data/observations?since=" + "2" * 41,
        ):
            assert (await client.get(path)).status == 400, path
        response = await client.patch("/v1/data/observations/1", data=b"{broken")
        assert await response.json() == {"error": "invalid_json"}
        response = await client.delete(f"/v1/data/uploads/{accepted.upload_id}", data=b"\xff")
        assert await response.json() == {"error": "invalid_json"}

    _with_data(tmp_path, body)


def test_delete_of_a_row_whose_path_is_not_an_archive_still_removes_the_row(tmp_path):
    async def body(client, receiver):
        accepted = await _upload(receiver)

        def outside(_relative):
            raise ValueError("not an archived upload")

        receiver._archive.remove_sync = outside
        response = await client.delete(
            f"/v1/data/uploads/{accepted.upload_id}", json={"confirm": accepted.upload_id}
        )
        assert response.status == 200
        assert receiver.database.get_upload_sync(accepted.upload_id) is None

    _with_data(tmp_path, body)


def test_delete_reports_an_index_that_would_not_update(tmp_path, monkeypatch):
    async def body(client, receiver):
        accepted = await _upload(receiver)

        def broken(*_args, **_kwargs):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(receiver.database, "delete_upload_sync", broken)
        response = await client.delete(
            f"/v1/data/uploads/{accepted.upload_id}", json={"confirm": accepted.upload_id}
        )
        assert response.status == 500
        assert await response.json() == {"error": "index_not_updated"}

    _with_data(tmp_path, body)
