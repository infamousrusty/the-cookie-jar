"""The map and saved-search routes of the admin socket (``data_api``, ``searches``).

As in ``test_service_data_api.py``: the real admin application in front of a
real, started receiver with uploads accepted through its own ingest path.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import CSV_UPLOAD, make_config, run  # noqa: E402

from wardrive_receiver.service import data_api  # noqa: E402
from wardrive_receiver.service.admin import build_admin_app  # noqa: E402
from wardrive_receiver.service.receiver import AdminError, Receiver  # noqa: E402
from wardrive_receiver.service.searches import MAX_SAVED_SEARCHES, SavedSearches  # noqa: E402


async def _upload(receiver: Receiver, payload: bytes = CSV_UPLOAD):
    _source_id, token = await receiver.add_source("Node North")
    source = receiver.authenticate(token)
    return await receiver.accept(
        token=token, source=source, payload=payload, content_type="text/csv", idempotency_key=None
    )


def _with_data(tmp_path, body):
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


def _many_positions(count: int) -> bytes:
    lines = [
        "WigleWifi-1.4,appRelease=1,model=x,release=1,device=x,display=x,board=x,brand=x",
        "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
        "AltitudeMeters,AccuracyMeters,Type",
    ]
    for i in range(count):
        lines.append(
            f"AA:BB:CC:00:{i // 256:02X}:{i % 256:02X},net-{i},[WPA2],"
            f"2026-10-13 00:{i // 60 % 60:02d}:{i % 60:02d},6,-{40 + i % 50},"
            f"51.{5000 + i:04d},-0.{1000 + i:04d},10,5,WIFI"
        )
    return ("\n".join(lines) + "\n").encode()


# -- the map ------------------------------------------------------------------


def test_map_points_carry_the_drawn_fields_only(tmp_path):
    async def body(client, receiver):
        await _upload(receiver)
        result = await _json(await client.get("/v1/data/map/points"))
        assert result["total"] == 1 and result["truncated"] is False
        assert result["limit"] == data_api.MAX_MAP_POINTS
        (point,) = result["items"]
        assert set(point) == set(data_api.MAP_FIELDS)
        assert isinstance(point["latitude"], float) and isinstance(point["longitude"], float)
        # Not the raw row, the vendor, the classification or the upload.
        for absent in ("raw_json", "vendor_name", "classification_confidence", "upload_id", "note"):
            assert absent not in point

    _with_data(tmp_path, body)


def test_map_points_follow_the_shared_filters_and_the_map_exclusion(tmp_path):
    async def body(client, receiver):
        await _upload(receiver, _many_positions(12))
        everything = await _json(await client.get("/v1/data/map/points"))
        assert everything["total"] == 12
        newest = await _json(await client.get("/v1/data/map/points?limit=5"))
        assert len(newest["items"]) == 5 and newest["truncated"] is True
        named = await _json(await client.get("/v1/data/map/points?query=net-11"))
        assert [p["ssid"] for p in named["items"]] == ["net-11"]
        strong = await _json(await client.get("/v1/data/map/points?min_rssi=-44"))
        assert {p["ssid"] for p in strong["items"]} == {"net-0", "net-1", "net-2", "net-3", "net-4"}
        # Marking an observation "exclude from map" takes it off the map.
        target = named["items"][0]["id"]
        response = await client.patch(
            f"/v1/data/observations/{target}",
            json={"note": "", "review_status": "ignored", "map_excluded": True},
        )
        await _json(response)
        assert (await _json(await client.get("/v1/data/map/points?query=net-11")))["total"] == 0

    _with_data(tmp_path, body)


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ("limit=0", "invalid_limit"),
        ("limit=5001", "invalid_limit"),
        ("limit=x", "invalid_limit"),
        ("has_gps=1", "unknown_filter"),
        ("page=2", "unknown_filter"),
        ("radio_type=wifi", "invalid_radio_type"),
        ("min_rssi=-40&max_rssi=-90", "invalid_rssi"),
        ("since=yesterday", "invalid_since"),
        ("query=a&query=b", "invalid_filter"),
        ("upload_id=../x", "invalid_upload_id"),
    ],
)
def test_map_filters_are_refused_not_clamped(tmp_path, query, code):
    async def body(client, _receiver):
        response = await client.get(f"/v1/data/map/points?{query}")
        assert (await _json(response, 400)) == {"error": code}

    _with_data(tmp_path, body)


# -- saved searches -------------------------------------------------------------


def test_a_search_is_saved_listed_replaced_and_deleted(tmp_path):
    async def body(client, receiver):
        assert await _json(await client.get("/v1/data/searches")) == {
            "items": [],
            "limit": MAX_SAVED_SEARCHES,
        }
        created = await _json(
            await client.post(
                "/v1/data/searches",
                json={
                    "name": "  Strong Wi-Fi ",
                    "filters": {"radio_type": "WIFI", "min_rssi": "-60.0", "review_status": "all"},
                },
            ),
            201,
        )
        # Kept as the views send them: trimmed, canonical, empty and "all" left out.
        assert created["name"] == "Strong Wi-Fi"
        assert created["filters"] == {"radio_type": "WIFI", "min_rssi": "-60"}
        assert len(created["id"]) == 32
        listed = await _json(await client.get("/v1/data/searches"))
        assert listed["items"] == [created]

        replaced = await _json(
            await client.put(
                f"/v1/data/searches/{created['id']}",
                json={"name": "Strong Wi-Fi", "filters": {"radio_type": "WIFI", "has_gps": "1"}},
            )
        )
        assert replaced["id"] == created["id"]
        assert replaced["filters"] == {"radio_type": "WIFI", "has_gps": "1"}

        # The file is owner-only and holds what was listed.
        path = receiver.saved_searches_path
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        stored = json.loads(path.read_text())
        assert stored["version"] == 1 and stored["items"][0]["filters"] == replaced["filters"]

        deleted = await client.delete(f"/v1/data/searches/{created['id']}")
        assert await _json(deleted) == {"id": created["id"], "deleted": True}
        assert (await _json(await client.delete(f"/v1/data/searches/{created['id']}"), 404)) == {
            "error": "search_not_found"
        }
        assert (await _json(await client.get("/v1/data/searches")))["items"] == []

    _with_data(tmp_path, body)


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"name": "x"}, "missing_field"),
        ({"name": "x", "filters": {}, "extra": 1}, "unknown_field"),
        ({"name": "", "filters": {}}, "invalid_name"),
        ({"name": "   ", "filters": {}}, "invalid_name"),
        ({"name": "x" * 65, "filters": {}}, "invalid_name"),
        ({"name": "bad\x00name", "filters": {}}, "invalid_name"),
        ({"name": 5, "filters": {}}, "invalid_name"),
        ({"name": "x", "filters": []}, "invalid_filters"),
        ({"name": "x", "filters": {"page": "2"}}, "invalid_filters"),
        ({"name": "x", "filters": {"limit": "5"}}, "invalid_filters"),
        ({"name": "x", "filters": {"min_rssi": -50}}, "invalid_filters"),
        ({"name": "x", "filters": {"radio_type": "wifi"}}, "invalid_radio_type"),
        ({"name": "x", "filters": {"since": "2026-02-30"}}, "invalid_since"),
        ({"name": "x", "filters": {"min_rssi": "-10", "max_rssi": "-90"}}, "invalid_rssi"),
        ({"name": "x", "filters": {"has_gps": "yes"}}, "invalid_has_gps"),
    ],
)
def test_a_search_is_checked_as_a_live_request(tmp_path, payload, code):
    async def body(client, receiver):
        response = await client.post("/v1/data/searches", json=payload)
        assert (await _json(response, 400)) == {"error": code}
        assert not receiver.saved_searches_path.exists()

    _with_data(tmp_path, body)


def test_names_are_unique_ids_are_closed_and_the_count_is_capped(tmp_path):
    async def body(client, _receiver):
        first = await _json(
            await client.post("/v1/data/searches", json={"name": "Flock", "filters": {}}), 201
        )
        clash = await client.post("/v1/data/searches", json={"name": "FLOCK", "filters": {}})
        assert (await _json(clash, 409)) == {"error": "search_name_taken"}
        # Renaming a search to its own name is not a clash.
        same = await client.put(
            f"/v1/data/searches/{first['id']}", json={"name": "Flock", "filters": {}}
        )
        await _json(same)
        for path in ("/v1/data/searches/../x", "/v1/data/searches/" + "A" * 32):
            response = await client.put(path, json={"name": "y", "filters": {}})
            assert response.status in (404, 405)
        missing = await client.put(
            "/v1/data/searches/" + "0" * 32, json={"name": "y", "filters": {}}
        )
        assert (await _json(missing, 404)) == {"error": "search_not_found"}
        for index in range(MAX_SAVED_SEARCHES - 1):
            await _json(
                await client.post("/v1/data/searches", json={"name": f"s{index}", "filters": {}}),
                201,
            )
        full = await client.post("/v1/data/searches", json={"name": "one more", "filters": {}})
        assert (await _json(full, 409)) == {"error": "search_limit"}
        listed = (await _json(await client.get("/v1/data/searches")))["items"]
        assert len(listed) == MAX_SAVED_SEARCHES
        assert listed[0]["name"] == "Flock"  # sorted by name, case folded

    _with_data(tmp_path, body)


def test_a_damaged_file_is_reported_and_never_overwritten(tmp_path):
    async def body(client, receiver):
        path = receiver.saved_searches_path
        path.write_text("{not json")
        listed = await client.get("/v1/data/searches")
        assert (await _json(listed, 500)) == {"error": "searches_unreadable"}
        saved = await client.post("/v1/data/searches", json={"name": "x", "filters": {}})
        assert (await _json(saved, 500)) == {"error": "searches_unreadable"}
        assert path.read_text() == "{not json"
        path.write_text(json.dumps({"items": "nope"}))
        assert (await client.get("/v1/data/searches")).status == 500

    _with_data(tmp_path, body)


def test_an_entry_edited_by_hand_is_checked_again_and_skipped(tmp_path, caplog):
    path = tmp_path / "saved_searches.json"
    good = {"id": "a" * 32, "name": "Good", "filters": {"radio_type": "WIFI"}, "updated_at": "t"}
    path.write_text(
        json.dumps(
            {
                "items": [
                    good,
                    {**good, "id": "b" * 32, "filters": {"radio_type": "wifi'; DROP"}},
                    {**good, "id": "c" * 32, "filters": {"unknown": "1"}},
                    {**good, "id": "not-an-id"},
                    {**good, "id": "d" * 32, "name": "\x00"},
                    {**good, "id": "e" * 32, "filters": {"min_rssi": -50}},
                    {**good, "id": "f" * 32, "updated_at": None},
                    "not an object",
                ]
            }
        )
    )
    store = SavedSearches(path, data_api.canonical_filters)
    assert store.list_sync() == [good]
    assert "skipped as invalid: count=7" in caplog.text


def test_a_write_that_fails_changes_nothing(tmp_path, monkeypatch):
    from wardrive_receiver.service import searches

    store = SavedSearches(tmp_path / "saved_searches.json", data_api.canonical_filters)
    store.save_sync(name="Kept", filters={})

    def refuse(*_args, **_kwargs):
        raise searches.StateError("disk full")

    monkeypatch.setattr(searches, "write_json_atomic", refuse)
    with pytest.raises(AdminError) as raised:
        store.save_sync(name="Lost", filters={})
    assert (raised.value.status, raised.value.code) == (500, "searches_not_saved")
    with pytest.raises(AdminError):
        store.delete_sync(search_id=store.list_sync()[0]["id"])
    assert [entry["name"] for entry in store.list_sync()] == ["Kept"]
