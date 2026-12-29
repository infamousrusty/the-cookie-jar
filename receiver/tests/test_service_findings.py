"""The receiver looks at what is uploaded by itself, and keeps what people say of it."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer
from service_helpers import INGEST_PATH, bearer, make_config, run

from wardrive_receiver.service import room
from wardrive_receiver.service.admin import build_admin_app
from wardrive_receiver.service.data_api import ACTOR_HEADER
from wardrive_receiver.service.ingest import build_ingest_app
from wardrive_receiver.service.receiver import Receiver

ACTOR = "b" * 32
FINDINGS = "/v1/data/findings"


def _twin(minute: int = 0) -> bytes:
    at = f"2026-10-01T10:{minute:02d}:00+00:00"
    common = {"Type": "WIFI", "SSID": "Example", "FirstSeen": at}
    return json.dumps(
        [
            {**common, "MAC": "0C:00:00:00:00:01", "AuthMode": "WPA2_PSK"},
            {**common, "MAC": "0C:00:00:00:00:02", "AuthMode": "OPEN"},
        ]
    ).encode()


class _Rig:
    def __init__(self, receiver, ingest, admin) -> None:
        self.receiver, self.ingest, self.admin = receiver, ingest, admin
        self.token = ""

    async def ask(self, method, path, **kwargs):
        async with self.admin.request(
            method, path, headers={ACTOR_HEADER: ACTOR}, **kwargs
        ) as response:
            return response.status, await response.json()

    async def upload(self, payload, key) -> str:
        if not self.token:
            _, self.token = await self.receiver.add_source("Van")
        headers = {**bearer(self.token), "Idempotency-Key": key}
        headers["Content-Type"] = "application/json"
        async with self.ingest.post(INGEST_PATH, data=payload, headers=headers) as response:
            return (await response.json())["upload_id"]

    async def looked(self):
        async with asyncio.timeout(20):
            while (await self.receiver.detection())["waiting"]:
                await asyncio.sleep(0.01)

    async def the_one(self, status="all"):
        await self.looked()
        _, page = await self.ask("GET", FINDINGS, params={"status": status})
        (item,) = page["items"]
        return item


async def _with(config, body):
    receiver = Receiver(config)
    await receiver.start()
    async with (
        TestClient(TestServer(build_ingest_app(receiver, config.ingest))) as ingest,
        TestClient(TestServer(build_admin_app(receiver))) as admin,
    ):
        try:
            return await body(_Rig(receiver, ingest, admin))
        finally:
            await receiver.stop()


def test_an_upload_is_looked_at_and_somebody_decides(tmp_path):
    async def body(rig):
        await rig.upload(_twin(), "one")
        item = await rig.the_one("open")
        assert (item["rule"], item["status"], item["severity"]) == (
            "wifi.open-twin",
            "new",
            "medium",
        )
        path = f"{FINDINGS}/{item['key']}"
        code, whole = await rig.ask("GET", path)
        assert code == 200 and whole["notes"] == [] and whole["said_by"][0]["said"]

        answer = await rig.ask("PATCH", path, json={"status": "escalated", "note": "Go there."})
        assert answer == (200, {"key": item["key"], "updated": True})
        _, whole = await rig.ask("GET", path)
        assert whole["status"] == "escalated"
        (note,) = whole["notes"]
        assert (note["text"], note["actor"]) == ("Go there.", ACTOR)

        # The audit says that there is a note, never what is in it.
        _, audit = await rig.ask("GET", "/v1/data/audit")
        (row,) = [row for row in audit["items"] if row["action"] == "finding_decided"]
        assert "Go there" not in json.dumps(row) and "escalated" in json.dumps(row)

        code, about = await rig.ask("GET", "/v1/data/detection")
        wifi = about["modules"][0]
        assert code == 200 and (wifi["name"], wifi["state"], wifi["found"]) == (
            *("wifi", "working"),
            1,
        )
        assert wifi["rules"][0]["missing"] and about["last_run"] and not about["waiting"]

    run(_with(make_config(tmp_path), body))


def test_nothing_is_looked_at_on_a_full_disk(tmp_path, monkeypatch):
    async def body(rig):
        monkeypatch.setattr(room, "free_bytes", lambda _folder: room.LOOKING - 1)
        await rig.upload(_twin(), "one-one-one-one-")
        await rig.receiver.detector.stop()
        assert not await rig.receiver.detector.look_at_one()
        assert (await rig.receiver.detection())["waiting"] == 1
        monkeypatch.setattr(room, "free_bytes", lambda _folder: room.LOOKING)
        assert await rig.receiver.detector.look_at_one()
        assert (await rig.receiver.detection())["waiting"] == 0

    run(_with(make_config(tmp_path), body))


@pytest.mark.parametrize(
    ("method", "path", "more", "code", "error"),
    [
        ("GET", FINDINGS, {"params": {"status": "guilty"}}, 400, "invalid_status"),
        ("GET", FINDINGS, {"params": {"module": "x"}}, 400, "invalid_module"),
        ("GET", FINDINGS, {"params": {"severity": "9"}}, 400, "invalid_severity"),
        ("GET", FINDINGS, {"params": {"page_size": "101"}}, 400, "invalid_page_size"),
        ("GET", f"{FINDINGS}/{'0' * 32}", {}, 404, "finding_not_found"),
        ("GET", f"{FINDINGS}/nothing", {}, 404, "finding_not_found"),
        ("PATCH", f"{FINDINGS}/{'0' * 32}", {"json": {"status": "new"}}, 404, "finding_not_found"),
        ("PATCH", f"{FINDINGS}/{'0' * 32}", {"json": {"status": "open"}}, 400, "invalid_status"),
        ("PATCH", f"{FINDINGS}/{'0' * 32}", {"json": {"status": []}}, 400, "invalid_status"),
        ("PATCH", f"{FINDINGS}/{'0' * 32}", {"json": {"note": "  "}}, 400, "missing_field"),
        ("PATCH", f"{FINDINGS}/{'0' * 32}", {"json": {"note": "x" * 5000}}, 400, "invalid_note"),
        ("PATCH", f"{FINDINGS}/{'0' * 32}", {"json": {"sure": 1}}, 400, "unknown_field"),
    ],
)
def test_what_is_refused(tmp_path, method, path, more, code, error):
    async def body(rig):
        answer = await rig.ask(method, path, **more)
        assert (answer[0], answer[1]["error"]) == (code, error)

    run(_with(make_config(tmp_path), body))


def test_a_decision_outlasts_a_restart_and_an_index_made_anew(tmp_path):
    async def decide(rig):
        await rig.upload(_twin(), "one")
        item = await rig.the_one()
        await rig.ask("PATCH", f"{FINDINGS}/{item['key']}", json={"status": "false_positive"})
        return item["key"]

    async def after(rig):
        item = await rig.the_one()
        await rig.ask("POST", "/v1/data/rebuild", json={"confirm": "rebuild"})
        async with asyncio.timeout(20):
            while rig.receiver.rebuilt["state"] == "running":
                await asyncio.sleep(0.01)
        again = await rig.the_one()
        assert item["status"] == again["status"] == "false_positive"
        assert (await rig.ask("GET", FINDINGS))[1]["items"] == []
        return again["key"]

    config = make_config(tmp_path)
    assert run(_with(config, decide)) == run(_with(config, after))


def test_deletion_by_age_leaves_the_uploads_of_an_escalated_finding(tmp_path):
    config = make_config(tmp_path)
    config = replace(config, storage=replace(config.storage, retention_days=14))
    late = datetime.now(UTC) + timedelta(days=30)

    async def body(rig):
        held = await rig.upload(_twin(), "one")
        item = await rig.the_one()
        path = f"{FINDINGS}/{item['key']}"
        await rig.ask("PATCH", path, json={"status": "escalated"})
        plain = json.dumps([{"MAC": "0C:00:00:00:00:09", "Type": "WIFI"}]).encode()
        await rig.upload(plain, "two")
        summary = await rig.receiver.purge_expired(late)
        assert summary["uploads_purged"] == 1 and summary["complete"]
        assert rig.receiver.database.upload_ids_sync() == {held}
        # Settled, it goes as everything does, and what was written about it goes too.
        await rig.ask("PATCH", path, json={"status": "acknowledged", "note": "About somebody."})
        assert (await rig.receiver.purge_expired(late))["uploads_purged"] == 1
        assert await rig.receiver.finding(item["key"]) is None
        kept = config.storage.data_dir / "finding_decisions.json"
        assert "somebody" not in kept.read_text(encoding="utf-8")

    run(_with(config, body))


def test_the_receiver_goes_on_without_its_modules(tmp_path, monkeypatch, caplog):
    async def body(rig):
        def broken():
            raise ValueError("0C:00:00:00:00:01")

        monkeypatch.setattr(rig.receiver.database, "look_for_findings_sync", broken)
        await rig.upload(_twin(), "one")
        async with asyncio.timeout(20):
            while "no upload was looked at" not in caplog.text:
                await asyncio.sleep(0.01)
        assert "ValueError" in caplog.text and "0C:00" not in caplog.text
        monkeypatch.undo()
        rig.receiver.detector.look_soon()
        assert (await rig.the_one())["uploads"] == 1

    run(_with(make_config(tmp_path), body))
