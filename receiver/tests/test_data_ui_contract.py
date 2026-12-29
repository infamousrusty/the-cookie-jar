"""The admin UI's wardrive data views, against the real receiver.

``bridge/tests/test_receiver_data.py`` drives the UI in front of a stand-in.
This file removes the stand-in: the real service on a real Unix socket, the
real UI application in front of it, a real upload through the real ingest
listener, and every data view's request made the way the browser makes it. It
also pins the values the two packages must agree on, which neither can import
from the other at run time.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest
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

from biscuit_bridge import receiver_admin, receiver_data
from biscuit_bridge.access import REMOTE_USER_GROUPS_HEADER, REMOTE_USER_ID_HEADER, WRITE_HEADER
from biscuit_bridge.receiver_admin import ReceiverAdmin
from biscuit_bridge.receiver_entities import ReceiverMonitor
from biscuit_bridge.webui import build_app
from wardrive_receiver import categories, exchange, exports, lookup_lists, map_layers, models
from wardrive_receiver.database import RADIO_ALIASES
from wardrive_receiver.detection import store as detection
from wardrive_receiver.detection.model import GRADES, Quality, Verdict
from wardrive_receiver.notes import REVIEW_STATES
from wardrive_receiver.service import archive, data_api, lookups, room, searches
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service.server import Service
from wardrive_receiver.service.settings import AdminConfig

WRITE = {WRITE_HEADER: "1"}
ADMIN = {REMOTE_USER_GROUPS_HEADER: "system-users,system-admin"}
ACTOR = "5f1e" * 8
SERVICE_SOURCES = Path(data_api.__file__).resolve().parent
PAGE_SOURCES = Path(receiver_data.__file__).resolve().parent / "webui_app" / "static"


class StubRunner:
    def state_snapshot(self) -> dict:
        return {"name": "Node", "transport": "ble", "counts": {}}


def _with_ui(tmp_path, body):
    root = short_directory()
    config = replace(make_config(tmp_path), admin=AdminConfig(socket=root / "run" / "admin.sock"))

    async def scenario():
        service = Service(config)
        await service.start()
        ui = TestClient(
            TestServer(build_app(StubRunner(), (), ReceiverAdmin(str(config.admin.socket))))
        )
        await ui.start_server()
        issued = await ReceiverAdmin(str(config.admin.socket)).add("North gate")
        url = f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}"
        headers = {**bearer(issued["token"]), "Content-Type": "text/csv"}
        async with ui.session.post(url, data=CSV_UPLOAD, headers=headers) as response:
            assert response.status == 200
        try:
            return await body(ui, service)
        finally:
            await ui.close()
            await service.stop()

    try:
        return run(scenario())
    finally:
        cleanup(root)


async def _get(ui, path: str, **headers: str):
    async with ui.get(path, headers={**ADMIN, **headers}) as resp:
        assert resp.status == 200, (path, await resp.text())
        return await resp.json()


def test_every_data_view_works_end_to_end(tmp_path):
    async def body(ui, service):
        stats = await _get(ui, "/app/api/data/stats")
        assert (stats["uploads"], stats["observations"], stats["mapped_observations"]) == (1, 2, 1)

        uploads = await _get(ui, "/app/api/data/uploads?query=North")
        (upload,) = uploads["items"]
        upload_id = upload["upload_id"]
        assert upload["source_name"] == "North gate"
        detail = await _get(ui, f"/app/api/data/uploads/{upload_id}")
        assert detail["sha256"] == upload["sha256"]

        mapped = await _get(ui, "/app/api/data/observations?has_gps=1&page_size=10")
        (observation,) = mapped["items"]
        assert observation["mac"] == "AA:BB:CC:DD:EE:FF"
        # Every field the UI may show is one the receiver really sends.
        assert set(receiver_data.OBSERVATION_FIELDS) <= set((await _raw_observations(service))[0])
        inspected = await _get(ui, f"/app/api/data/observations/{observation['id']}")
        assert inspected["raw"]

        async with ui.patch(
            f"/app/api/data/observations/{observation['id']}",
            json={
                "note": "check later",
                "review_status": "interesting",
                "map_excluded": True,
                "upload_id": inspected["upload_id"],
                "source_row": inspected["source_row"],
            },
            headers={**WRITE, **ADMIN, REMOTE_USER_ID_HEADER: ACTOR},
        ) as resp:
            assert resp.status == 200
        after = await _get(ui, "/app/api/data/observations?review_status=interesting")
        assert after["total"] == 1 and after["items"][0]["note"] == "check later"
        assert (await _get(ui, "/app/api/data/stats"))["mapped_observations"] == 0

        devices = await _get(ui, "/app/api/data/devices")
        assert devices["total"] == 2
        device = devices["items"][0]
        profile = await _get(
            ui,
            "/app/api/data/devices/profile?"
            f"technology={device['technology']}&address={device['mac'].replace(':', '%3A')}",
        )
        assert profile["summary"]["observations"] == 1
        assert [source["name"] for source in profile["sources"]] == ["North gate"]
        # Nothing that the page is given is a field that the receiver does not have.
        assert None not in (device["group"], device["level"], device["is_lasting"])
        assert (stats["devices"], stats["remember_devices_days"]) == (2, 0)
        assert sum(stats["groups"].values()) == 2
        for path in ("devices", "observations"):
            of_a_kind = await _get(ui, f"/app/api/data/{path}?group={device['group']}")
            assert of_a_kind["total"] == stats["groups"][device["group"]]
            async with ui.get(f"/app/api/data/{path}?group=x", headers=ADMIN) as resp:
                assert (resp.status, (await resp.json())["error"]) == (400, "invalid_group")

        sessions = await _get(ui, "/app/api/data/sessions")
        assert sessions["items"][0]["upload_id"] == upload_id
        health = await _get(ui, "/app/api/data/health")
        assert health["integrity"]["ok"] is True

        async with ui.post(
            f"/app/api/data/uploads/{upload_id}/original",
            headers={**WRITE, **ADMIN, REMOTE_USER_ID_HEADER: ACTOR},
        ) as resp:
            assert resp.status == 200
            assert await resp.read() == CSV_UPLOAD
            assert resp.headers["Content-Disposition"] == (
                f'attachment; filename="wardrive-upload-{upload_id}.csv"'
            )
            assert resp.headers["X-Upload-Sha256"] == upload["sha256"]

        async with ui.post(
            "/app/api/data/reindex", headers={**WRITE, **ADMIN, REMOTE_USER_ID_HEADER: ACTOR}
        ) as resp:
            assert await resp.json() == {
                "indexed": 0,
                "missing": 0,
                "quarantined": 0,
                "deferred": 0,
            }

        async with ui.delete(
            f"/app/api/data/uploads/{upload_id}",
            json={"confirm": upload_id},
            headers={**WRITE, **ADMIN, REMOTE_USER_ID_HEADER: ACTOR},
        ) as resp:
            assert await resp.json() == {"upload_id": upload_id, "deleted": True}
        assert (await _get(ui, "/app/api/data/stats"))["observations"] == 0

        audit = await _get(ui, "/app/api/data/audit")
        actions = [entry["action"] for entry in audit["items"]]
        assert actions[:4] == [
            "delete_upload",
            "reindex",
            "upload_downloaded",
            "update_observation",
        ]
        assert all(entry["details"].get("actor") == ACTOR for entry in audit["items"][:4])

        async with ui.get(
            "/app/api/data/stats", headers={REMOTE_USER_GROUPS_HEADER: "system-users"}
        ) as resp:
            assert resp.status == 403

    _with_ui(tmp_path, body)


def test_what_arrives_is_shown_before_it_is_stored(tmp_path):
    async def body(ui, service):
        nothing = await _get(ui, "/app/api/data/live")
        assert (nothing["senders"], nothing["items"], nothing["keep_seconds"]) == ([], [], 21600)
        heard = [
            {
                **{"t": "wifi", "mac": "02:00:00:00:00:01", "ssid_hex": b"Net".hex()},
                **{"rssi": -50, "lat": 54.1, "lon": -31.2, "acc": 5},
            },
            {"t": "find", "mac": "02:00:00:00:00:02", "found": "FLOCK", "radio": "ble"},
            {"t": "aircraft", "id": "400001"},
        ]
        admin = ReceiverAdmin(str(service.receiver.config.admin.socket))
        own = {"kind": "board", "one": "one", "name": "Board", "session": "s" * 16}
        assert await admin.keep(**own, number=0, lines=heard) == 3

        now = await _get(ui, "/app/api/data/live")
        (sender,) = now["senders"]
        assert set(sender) == set(receiver_data.LIVE_SENDER_FIELDS)
        assert (sender["name"], sender["kept"], None in sender.values()) == ("Board", 3, False)
        assert [(one["group"], one["kind"], one["id"]) for one in now["items"]] == [
            ("air_and_sea", "aircraft", "400001"),
            ("cameras", "find", "02:00:00:00:00:02"),
            ("networks", "ap", "02:00:00:00:00:01"),
        ]
        shown = service.receiver.live.snapshot()["items"]
        assert all(set(receiver_data.LIVE_ITEM_FIELDS) == set(one) for one in shown)
        (way,) = now["ways"]
        assert way == {
            **{"source_id": sender["source_id"], "latitude": 54.1, "longitude": -31.2},
            "segments": [[[54.1, -31.2]]],
        }
        # And then only what is new.
        newer = f"/app/api/data/live?run={now['run']}&number={now['number']}"
        again = await _get(ui, newer)
        assert (len(again["senders"]), again["items"], again["ways"]) == (1, [], [])
        # The file of the scenario, and nothing of this yet.
        assert (await _get(ui, "/app/api/data/stats"))["uploads"] == 1

    _with_ui(tmp_path, body)


def test_a_damaged_index_is_made_anew_through_the_page(tmp_path):
    async def body(ui, service):
        receiver, admin = service.receiver, ReceiverAdmin(str(service.config.admin.socket))
        await receiver.detector.stop()  # what it writes changes the size of the index
        monitor = ReceiverMonitor(admin, Mock(is_connected=False))

        async def ask(method, path, **more):
            headers = {**WRITE, **ADMIN, REMOTE_USER_ID_HEADER: ACTOR}
            async with ui.request(method, f"/app/api/{path}", headers=headers, **more) as resp:
                return resp.status, await resp.json()

        stats = await _get(ui, "/app/api/data/stats")
        assert stats["index_bytes"] > stats["archive_bytes"] > 0
        before = await _get(ui, "/app/api/data/rebuild")
        assert before.pop("free_bytes") > before.pop("needed_bytes") > stats["archive_bytes"]
        assert before == {"state": "none"}
        first = await _get(ui, "/app/api/data/observations/1")
        note = {"note": "kept", "review_status": "new", "map_excluded": False}
        note |= {name: first[name] for name in ("upload_id", "source_row")}
        assert (await ask("PATCH", "data/observations/1", json=note))[0] == 200
        note["source_row"] += 1  # As from a page that is older than the index.
        changed = await ask("PATCH", "data/observations/1", json=note)
        assert changed == (409, {"error": "observation_changed"})

        receiver._give_up_index("a page is wrong")
        assert await ask("GET", "data/stats") == (502, {"error": "index_damaged"})
        assert (await ask("GET", "receiver"))[1]["status"]["index_damaged"] == 1
        await monitor.poll_once()
        assert [finding.code for finding in monitor.findings] == ["STO-06"]

        async with receiver._hold.change():  # It waits for what has begun.
            began = await ask("POST", "data/rebuild", json={"confirm": "rebuild"})
            assert began == (202, {"state": "running", "uploads": 0, "done": 0})
            assert await ask("GET", "data/stats") == (502, {"error": "index_being_rebuilt"})
            await monitor.poll_once()
            assert (monitor.available, monitor.findings) == (False, ())
        await receiver._rebuilding
        result = await _get(ui, "/app/api/data/rebuild")
        assert result.pop("state") == "done" and result.pop("finished_at").endswith("+00:00")
        assert result.pop("free_bytes") > result.pop("needed_bytes") > 0
        assert tuple(result) == receiver_data.REBUILD_FIELDS["done"]
        assert (result["uploads"], result["annotations"], result["failed"]) == (1, 1, 0)
        assert await _get(ui, "/app/api/data/stats") == {
            **stats,
            "index_bytes": receiver.database.size_sync(),
            # The note is in the archive too.
            "archive_bytes": receiver._archive.size_bytes_sync(),
        }
        audit = await _get(ui, "/app/api/data/audit")
        assert audit["items"][0]["action"] == "index_rebuilt"
        assert audit["items"][0]["details"] == {**result, "actor": ACTOR}
        await monitor.poll_once()
        assert (monitor.available, monitor.findings) == (True, ())

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(room, "free_bytes", lambda _directory: 0)
            refused = await ask("POST", "data/rebuild", json={"confirm": "rebuild"})
        assert refused == (502, {"error": "not_enough_disk_space"})

    _with_ui(tmp_path, body)


async def _send(ui, service, rows: bytes) -> None:
    """Upload CSV rows under the header of ``CSV_UPLOAD``, as a node would."""
    issued = await ReceiverAdmin(str(service.config.admin.socket)).add("South gate")
    async with ui.session.post(
        f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}",
        data=b"\n".join(CSV_UPLOAD.split(b"\n")[:2]) + b"\n" + rows,
        headers={**bearer(issued["token"]), "Content-Type": "text/csv"},
    ) as response:
        assert response.status == 200


async def _raw_observations(service: Service) -> list[dict]:
    receiver = service.receiver
    page = await receiver.read(receiver.database.list_observations_sync, page_size=5)
    return page["items"]


def test_the_map_and_saved_searches_work_end_to_end(tmp_path):
    async def body(ui, service):
        summary = await _get(ui, "/app/api/data/map/summary?radio_type=WIFI")
        assert summary == {
            "total": 1,
            "bounds": {"south": 54.5, "west": -1.1, "north": 54.5, "east": -1.1},
        }
        area = "south=54&west=-2.000001&north=55&east=-1"
        view = await _get(ui, f"/app/api/data/map/view?{area}&zoom=12&radio_type=WIFI")
        (point,) = view["items"]
        assert point["mac"] == "AA:BB:CC:DD:EE:FF"
        assert set(point) == set(receiver_data.MAP_FIELDS)
        assert (view["in_view"], view["truncated"]) == (1, False)
        nothing = await _get(ui, "/app/api/data/map/summary?radio_type=BLE")
        assert nothing == {"total": 0, "bounds": None}
        config = await _get(ui, "/app/api/data/map/config")
        assert config == {"tiles": None, "refused": None}

        # A drive long enough to be a line, and enough of it to be counted.
        rows = "".join(
            f"02:00:00:00:00:{i:02X},net-{i},WIFI,2026-10-12 01:00:{i:02d},"
            f"{54.6 + i / 1e4:.6f},-1.2,-50,8\n"
            for i in range(30)
        )
        await _send(ui, service, rows.encode())
        counted = await _get(ui, f"/app/api/data/map/view?{area}&zoom=9&limit=10")
        assert set(counted) == {"cells", "in_view"}
        assert counted["in_view"] == 31 == sum(cell["count"] for cell in counted["cells"])
        assert set(counted["cells"][0]) == {"latitude", "longitude", "count", "radio_types"}
        tracks = await _get(ui, f"/app/api/data/map/tracks?{area}&limit=1")
        (drive,) = tracks["items"]
        # The first upload has one position: something in view, but no drive.
        assert tracks["more"] is False
        assert drive["distance_m"] == 322
        assert drive["segments"] == [[[54.6, -1.2], *drive["segments"][0][1:-1], [54.6029, -1.2]]]

        filters = {"radio_type": "WIFI", "min_rssi": "-80", "has_gps": "1"}
        async with ui.post(
            "/app/api/data/searches",
            json={"name": "Wi-Fi with a position", "filters": filters},
            headers={**WRITE, **ADMIN},
        ) as resp:
            assert resp.status == 201
            created = await resp.json()
        assert created["filters"] == filters
        listed = await _get(ui, "/app/api/data/searches")
        assert listed == {"items": [created], "limit": 50}
        # The saved filters run as they are on both views.
        query = "&".join(f"{key}={value}" for key, value in created["filters"].items())
        assert (await _get(ui, f"/app/api/data/observations?{query}"))["total"] == 31
        async with ui.put(
            f"/app/api/data/searches/{created['id']}",
            json={"name": "Renamed", "filters": {}},
            headers={**WRITE, **ADMIN},
        ) as resp:
            assert (await resp.json())["name"] == "Renamed"
        async with ui.delete(
            f"/app/api/data/searches/{created['id']}", headers={**WRITE, **ADMIN}
        ) as resp:
            assert await resp.json() == {"id": created["id"], "deleted": True}
        # A refusal from the receiver arrives as its known code.
        async with ui.post(
            "/app/api/data/searches",
            json={"name": "x", "filters": {"since": "2026-02-30"}},
            headers={**WRITE, **ADMIN},
        ) as resp:
            assert (resp.status, await resp.json()) == (400, {"error": "invalid_since"})

    _with_ui(tmp_path, body)


def test_the_largest_view_the_receiver_can_send_still_arrives(tmp_path):
    """Two thousand records whose every text is as long as it gets, in 4-byte characters."""

    async def body(ui, service):
        wide = "\N{HONEYBEE}"
        rows = "".join(
            f"{wide * 60}{i:04d},{wide * 80},WIFI,{wide * 90},54.6,-1.2,-50,8\n"
            for i in range(receiver_data.MAX_MAP_POINTS)
        )
        await _send(ui, service, rows.encode())
        area = "south=54.55&west=-2&north=55&east=-1"
        view = await _get(ui, f"/app/api/data/map/view?{area}&zoom=12")
        assert len(view["items"]) == view["in_view"] == receiver_data.MAX_MAP_POINTS
        assert view["items"][0]["ssid"] == wide * 64
        assert view["items"][0]["timestamp"] is None  # what is no time is not kept as one

    _with_ui(tmp_path, body)


def test_export_lookup_lists_and_signatures_work_end_to_end(tmp_path, monkeypatch):
    rules = json.dumps(
        {
            "schema_version": 1,
            "kind": "classification_rules",
            "rules": [
                {
                    "id": "test-net",
                    "category": "TEST_NETWORK",
                    "match": [{"field": "SSID", "operator": "prefix", "value": "test-"}],
                }
            ],
        }
    ).encode()
    url = "https://raw.githubusercontent.com/example/lists/main/rules.json"

    async def fetched(address: str) -> bytes:
        assert address == url
        return rules

    # The receiver's own fetcher, replaced at the one point it touches the network.
    monkeypatch.setattr(lookups, "fetch_document", fetched)

    async def body(ui, _service):
        writes = {**WRITE, **ADMIN, REMOTE_USER_ID_HEADER: ACTOR}
        async with ui.post(
            "/app/api/data/export",
            json={"format": "csv", "profile": "share_safe", "filters": {"radio_type": "WIFI"}},
            headers=writes,
        ) as resp:
            assert resp.status == 200, await resp.text()
            payload = await resp.read()
            assert resp.headers["Content-Type"].startswith("text/csv")
            assert resp.headers["X-Export-Sha256"] == hashlib.sha256(payload).hexdigest()
            assert resp.headers["X-Export-Rows"] == "1"
            assert "sandbox" in resp.headers["Content-Security-Policy"]
            assert re.fullmatch(
                r'attachment; filename="cookie-jar-share-safe-\d{8}T\d{6}Z\.csv"',
                resp.headers["Content-Disposition"],
            )
        assert b"REDACTED" in payload and b"AA:BB:CC:DD:EE:FF" not in payload
        async with ui.post(
            "/app/api/data/export",
            json={"format": "json", "profile": "evidence", "confirm": "evidence"},
            headers=writes,
        ) as resp:
            assert resp.status == 200
            evidence = json.loads(await resp.read())["observations"]
        assert {item["mac"] for item in evidence} >= {"AA:BB:CC:DD:EE:FF"}
        audit = await _get(ui, "/app/api/data/audit")
        actions = [entry["action"] for entry in audit["items"]]
        assert actions[:2] == ["evidence_exported", "data_exported"]
        assert audit["items"][0]["details"]["actor"] == ACTOR

        pin = hashlib.sha256(rules).hexdigest()
        async with ui.post(
            "/app/api/data/lookups",
            json={
                "name": "Test rules",
                "kind": "classification_rules",
                "url": url,
                "expected_sha256": pin.upper(),
            },
            headers=writes,
        ) as resp:
            assert resp.status == 201, await resp.text()
            added = await resp.json()
        assert added["sha256"] == pin and added["entry_count"] == 1
        listed = await _get(ui, "/app/api/data/lookups")
        assert [item["origin"] for item in listed["items"]] == ["built_in"] * 4 + ["remote"]
        signatures = await _get(ui, "/app/api/data/signatures")
        assert signatures["rules"][0]["id"] == "test-net"
        assert signatures["rules"][0]["origin"] == "Test rules"
        async with ui.put(
            f"/app/api/data/lookups/{added['id']}",
            json={"expected_sha256": "0" * 64},
            headers=writes,
        ) as resp:
            assert (resp.status, await resp.json()) == (409, {"error": "lookup_pin_mismatch"})
        async with ui.delete(
            f"/app/api/data/lookups/{added['id']}", json={"confirm": added["id"]}, headers=writes
        ) as resp:
            assert await resp.json() == {"id": added["id"], "deleted": True}

    _with_ui(tmp_path, body)


def test_every_radio_that_is_stored_can_be_asked_for(tmp_path):
    """The labels come from the uploads, and the page offers those that there are."""

    async def body(ui, service):
        records = [
            {"MAC": f"02:00:00:00:00:{number:02X}", "radio": radio, "lat": 54.5, "lon": -1.1}
            for number, radio in enumerate(("Sub-GHz", "NB-IoT+", "Zigbee 3.0", "WCDMA"))
        ]
        issued = await ReceiverAdmin(str(service.config.admin.socket)).add("South gate")
        async with ui.session.post(
            f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}",
            json=records,
            headers=bearer(issued["token"]),
        ) as response:
            assert response.status == 200
        labels = (await _get(ui, "/app/api/data/stats"))["radio_types"]
        assert {"SUB-GHZ", "NB-IOT+", "ZIGBEE_3_0", "CELLULAR"} < set(labels)
        for label, count in labels.items():
            asked = urlencode({"radio_type": label})
            assert (await _get(ui, f"/app/api/data/observations?{asked}"))["total"] == count
            asked = urlencode({"technology": label})
            assert (await _get(ui, f"/app/api/data/devices?{asked}"))["total"] == count
        async with ui.post(
            "/app/api/data/searches",
            json={"name": "One radio", "filters": {"radio_type": "NB-IOT+"}},
            headers={**WRITE, **ADMIN},
        ) as resp:
            assert resp.status == 201, await resp.text()

    _with_ui(tmp_path, body)


def _of_the_page(source: str, name: str) -> str:
    """A constant list or table in one of the page's scripts, as it is written there."""
    text = (PAGE_SOURCES / source).read_text(encoding="utf-8")
    found = re.search(
        rf"^(?:export )?const {name} = ([\[{{].*?[\]}}]);$", text, re.MULTILINE | re.DOTALL
    )
    assert found, f"{name} is not in {source} any more: update this test"
    return found[1]


def _texts(written: str) -> list[str]:
    return re.findall(r'"([^"]*)"', written)


def _first_of_each(written: str) -> list[str]:
    return re.findall(r'\[\s*"([^"]*)",', written)


def _keys(written: str) -> list[str]:
    return re.findall(r"(?:^\{?|,)\s*([A-Za-z_]+):", written, re.MULTILINE)


def test_the_lists_in_the_page_are_the_receivers():
    paged = {"page", "page_size"}
    observations = _texts(_of_the_page("data.js", "OBSERVATION_FILTERS"))
    assert set(observations) == data_api._FILTERS_OBSERVATIONS - {"page_size"}
    devices = _texts(_of_the_page("data.js", "DEVICE_FILTERS"))
    assert set(devices) == data_api._FILTERS_DEVICES - {"page_size"}
    named = _keys(_of_the_page("data.js", "FILTER_NAMES"))
    assert set(named) == (data_api._FILTERS_OBSERVATIONS | data_api._FILTERS_DEVICES) - paged
    groups = re.findall(r'(\w+): "([^"]+)"', _of_the_page("ui.js", "GROUPS"))
    assert dict(groups) == dict(categories.GROUPS)
    assert tuple(dict(groups)) == tuple(categories.GROUPS) == receiver_data.GROUPS
    states = _first_of_each(_of_the_page("data.js", "REVIEW_STATES"))
    assert set(states) == REVIEW_STATES
    decimals = _first_of_each(_of_the_page("data.js", "DECIMALS"))
    assert sorted(map(int, decimals)) == list(data_api.SHARE_SAFE_DECIMALS)
    kinds = _first_of_each(_of_the_page("settings.js", "KINDS"))
    assert set(kinds) == lookup_lists.LOOKUP_KINDS
    operators = _keys(_of_the_page("settings.js", "OPERATORS"))
    assert set(operators) == receiver_data.RULE_OPERATORS
    radios = _keys(_of_the_page("mapview.js", "TECH_NAMES"))
    assert set(radios) <= set(RADIO_ALIASES.values())
    for written in (observations, devices, named, states, decimals, kinds, operators, radios):
        assert written and len(set(written)) == len(written)


def test_a_finding_is_shown_and_decided_through_the_page(tmp_path):
    def heard(last, auth):
        at = {"Type": "WIFI", "SSID": "Example", "FirstSeen": "2026-10-01T10:00:00Z"}
        return {**at, "MAC": f"0C:00:00:00:00:0{last}", "AuthMode": auth}

    async def body(ui, service):
        payload = json.dumps([heard(1, "WPA2_PSK"), heard(2, "OPEN")]).encode()
        admin = ReceiverAdmin(str(service.config.admin.socket))
        issued = await admin.add("Van")
        url = f"http://127.0.0.1:{service.ingest_port}{INGEST_PATH}"
        headers = {**bearer(issued["token"]), "Content-Type": "application/json"}
        async with ui.session.post(url, data=payload, headers=headers) as response:
            assert response.status == 200
        async with asyncio.timeout(20):
            while (await _get(ui, "/app/api/data/detection"))["waiting"]:
                await asyncio.sleep(0.01)
        (one,) = (await _get(ui, "/app/api/data/findings?severity=medium&module=wifi"))["items"]
        path = f"/app/api/data/findings/{one['key']}"
        whole = await _get(ui, path)
        # Every field that the page may show is one that the receiver sends.
        assert None not in (*one.values(), *whole["said_by"][0].values())
        assert whole["said_by"][0]["facts"]["name"] == "Example" and whole["could_be"]
        assert (await _get(ui, "/app/api/data/stats"))["open_findings"] == {"medium": 1}
        headers = {**WRITE, **ADMIN, REMOTE_USER_ID_HEADER: ACTOR}
        decision = {"status": "trusted", "note": "Mine."}
        async with ui.patch(path, json=decision, headers=headers) as response:
            assert response.status == 200
        after = await _get(ui, path)
        assert after["status"] == "trusted" and after["notes"][0]["actor"] == ACTOR
        assert (await _get(ui, "/app/api/data/findings"))["items"] == []
        about = await _get(ui, "/app/api/data/detection")
        for module in about["modules"]:
            assert None not in module.values() and None not in module["rules"][0].values()

    _with_ui(tmp_path, body)


def test_the_ui_and_the_receiver_agree_on_limits_and_formats():
    for name in (
        "MAX_QUERY_LENGTH",
        "MAX_NOTE_LENGTH",
        "MAX_ADDRESS_LENGTH",
        "MAX_OBSERVATION_ID",
        "MIN_RSSI",
        "MAX_RSSI",
        "MAX_PAGE",
        "MAX_SESSIONS",
        "PAGE_SIZE",
        "UPLOAD_FIELDS",
        "MAX_MAP_POINTS",
        "MAX_MAP_TRACKS",
        "MAP_FIELDS",
        "SAVED_FILTER_KEYS",
    ):
        assert getattr(receiver_data, name) == getattr(data_api, name), name
    for ours, theirs in (
        ("MIN_ZOOM", "MIN_ZOOM"),
        ("MAX_ZOOM", "MAX_ZOOM"),
        ("MAX_MAP_CELLS", "MAX_CELLS"),
        ("MAX_TRACK_VERTICES", "MAX_TRACK_VERTICES"),
    ):
        assert getattr(receiver_data, ours) == getattr(map_layers, theirs), ours
    assert receiver_data.EXPORT_FORMATS == data_api.EXPORT_FORMATS
    assert receiver_data.EXPORT_PROFILES == exchange.PROFILES
    assert set(receiver_data.EXPORT_TYPES) == set(exports.FORMATS)
    assert {
        name for name, kind in exports.FORMATS.items() if kind.profiles == (exchange.EVIDENCE,)
    } == receiver_data.EVIDENCE_ONLY_FORMATS
    assert exports.MAX_BYTES < receiver_admin.MAX_EXPORT_BYTES
    assert tuple(data_api.SHARE_SAFE_DECIMALS) == receiver_data.SHARE_SAFE_DECIMALS
    assert receiver_data.MAX_EXPORT_ROWS == receiver_module.MAX_EXPORT_ROWS
    assert receiver_data.MAX_SIGNATURES_SHOWN == receiver_module.MAX_SIGNATURES_SHOWN
    assert set(receiver_data.LOOKUP_KINDS) == lookup_lists.LOOKUP_KINDS
    assert receiver_data.MAX_LOOKUP_LISTS == lookup_lists.MAX_LOOKUP_LISTS
    assert receiver_data.MAX_LOOKUP_NAME == lookup_lists.MAX_LOOKUP_NAME_LENGTH
    assert receiver_data.MAX_LOOKUP_URL == lookup_lists.MAX_LOOKUP_URL_LENGTH
    remote = lookup_lists.public_lookup_list(
        {"id": "f" * 32, "name": "n", "kind": "ieee_oui", "url": "u"}
    )
    assert set(receiver_data.LOOKUP_FIELDS) == set(remote)
    for built_in in lookup_lists.default_lookup_lists():
        assert set(built_in) <= set(receiver_data.LOOKUP_FIELDS)
    assert receiver_data.MAX_SAVED_SEARCHES == searches.MAX_SAVED_SEARCHES
    assert receiver_data.MAX_SEARCH_NAME == searches.MAX_NAME_LENGTH
    assert receiver_data.REVIEW_STATES == REVIEW_STATES
    assert set(detection.STATUSES) == receiver_data.FINDING_STATUSES
    assert {module.name for module in detection.MODULES} == receiver_data.FINDING_MODULES
    assert set(GRADES) == receiver_data.GRADES
    page = (PAGE_SOURCES / "findings.js").read_text(encoding="utf-8")
    for word in (*detection.STATUSES, *receiver_data.FINDING_MODULES, *Verdict, *Quality, *GRADES):
        assert re.search(rf"\b{word}:", page), word
    assert receiver_data.PAYLOAD_EXTENSIONS == archive.PAYLOAD_EXTENSIONS
    assert receiver_admin.ACTOR_HEADER == data_api.ACTOR_HEADER
    assert receiver_data._ACTOR.pattern == data_api._ACTOR.pattern
    assert receiver_data._UPLOAD_ID.pattern == data_api._UPLOAD_ID.pattern
    assert receiver_data._LABEL.pattern == models.LABEL.pattern
    # A note the UI lets through fits the admin socket's body limit.
    from wardrive_receiver.service import admin

    assert receiver_data.MAX_NOTE_LENGTH * 4 * 2 + 256 < admin._MAX_BODY_BYTES


def test_the_ui_knows_every_refusal_the_data_routes_can_send():
    source = "".join(
        (SERVICE_SOURCES / name).read_text(encoding="utf-8")
        for name in ("data_api.py", "receiver.py", "admin.py", "searches.py", "lookups.py")
    )
    sent = set(re.findall(r'(?:AdminError|_fail)\(\s*\d+,\s*"([a-z_]+)"', source))
    # Codes built from the parameter name: invalid_<parameter>.
    templated = set(re.findall(r'f"invalid_\{key\}"', source))
    assert templated, "the templated codes moved: update this test"
    parameters = set(
        re.findall(r'parse_(?:int|text|label|when|bool)\(\s*params,\s*"([a-z_]+)"', source)
    )
    assert {"page", "page_size", "query", "since", "until", "limit"} <= parameters
    sent |= {f"invalid_{name}" for name in parameters}
    # The lookup store's table of normaliser refusals.
    store = (SERVICE_SOURCES / "lookups.py").read_text(encoding="utf-8")
    table = set(re.findall(r'\(\d{3}, "([a-z_]+)"\)', store))
    assert "lookup_pin_mismatch" in table, "the lookup refusals moved: update this test"
    sent |= table
    # The UI's own checks make these unreachable: it sends a well-formed actor
    # id or none.
    unreachable = {"invalid_actor"}
    assert sent - unreachable <= receiver_admin._KNOWN_ERRORS, sorted(
        sent - unreachable - receiver_admin._KNOWN_ERRORS
    )
