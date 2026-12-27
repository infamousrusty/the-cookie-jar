"""The map and saved-search routes of the admin socket (``data_api``, ``searches``).

As in ``test_service_data_api.py``: the real admin application in front of a
real, started receiver with uploads accepted through its own ingest path.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import threading

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import CSV_UPLOAD, make_config, run  # noqa: E402

from wardrive_receiver import map_layers  # noqa: E402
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


# Everything ``_many_positions`` makes lies in here.
AREA = "south=51.4&west=-0.3&north=51.7&east=0"


def _csv(*rows: tuple[str, str, float, float]) -> bytes:
    """An upload of ``(name, time, latitude, longitude)`` rows, each its own device."""
    lines = _many_positions(0).decode().splitlines()
    lines += [
        f"02:00:00:00:{i // 256:02X}:{i % 256:02X},{name},[WPA2],{when},6,-50,"
        f"{lat:.6f},{lon:.6f},10,5,WIFI"
        for i, (name, when, lat, lon) in enumerate(rows)
    ]
    return ("\n".join(lines) + "\n").encode()


def test_a_close_view_carries_single_observations_and_the_drawn_fields_only(tmp_path):
    async def body(client, receiver):
        await _upload(receiver)
        result = await _json(
            await client.get("/v1/data/map/view?south=54&west=-2&north=55&east=-1&zoom=12")
        )
        assert set(result) == {"items", "in_view", "truncated"}
        assert (result["in_view"], result["truncated"]) == (1, False)
        (point,) = result["items"]
        assert set(point) == set(data_api.MAP_FIELDS)
        assert isinstance(point["latitude"], float) and isinstance(point["longitude"], float)
        # Not the raw row, the vendor, the classification or the upload.
        for absent in ("raw_json", "vendor_name", "classification_confidence", "upload_id", "note"):
            assert absent not in point
        # The same position from the other side of the world.
        elsewhere = await _json(
            await client.get("/v1/data/map/view?south=54&west=1&north=55&east=2&zoom=12")
        )
        assert elsewhere == {"items": [], "in_view": 0, "truncated": False}

    _with_data(tmp_path, body)


def test_a_view_with_more_than_it_can_hold_is_counted_and_nothing_is_left_out(tmp_path):
    async def body(client, receiver):
        await _upload(receiver, _many_positions(120))
        view = f"/v1/data/map/view?{AREA}"
        for zoom in (2, 9, 14, 18):
            counted = await _json(await client.get(f"{view}&zoom={zoom}&limit=100"))
            assert set(counted) == {"cells", "in_view"}
            assert counted["in_view"] == 120 == sum(cell["count"] for cell in counted["cells"])
            for cell in counted["cells"]:
                assert cell["radio_types"] == {"WIFI": cell["count"]}
                assert 51.5 <= cell["latitude"] <= 51.512 and -0.112 <= cell["longitude"] <= -0.1
        # Exactly as many as fit are single.
        single = await _json(await client.get(f"{view}&zoom=9&limit=120"))
        assert len(single["items"]) == 120 and single["truncated"] is False
        # Closer than the closest zoom there is nothing to count into: the
        # newest are given, and the answer says that there are more.
        newest = await _json(await client.get(f"{view}&zoom=19&limit=5"))
        assert [p["ssid"] for p in newest["items"]] == [f"net-{i}" for i in range(119, 114, -1)]
        assert (newest["in_view"], newest["truncated"]) == (120, True)

    _with_data(tmp_path, body)


def test_every_map_layer_follows_the_shared_filters_and_the_map_exclusion(tmp_path):
    async def body(client, receiver):
        await _upload(receiver, _many_positions(12))

        async def layers(query):
            view = await _json(await client.get(f"/v1/data/map/view?{AREA}&zoom=15&{query}"))
            summary = await _json(await client.get(f"/v1/data/map/summary?{query}"))
            tracks = await _json(await client.get(f"/v1/data/map/tracks?{AREA}&{query}"))
            assert summary["total"] == view["in_view"] == len(view["items"])
            return view["items"], summary["bounds"], tracks["items"]

        points, bounds, drives = await layers("")
        assert len(points) == 12 and len(drives) == 1
        assert bounds == {
            "south": pytest.approx(51.5),
            "west": pytest.approx(-0.1011),
            "north": pytest.approx(51.5011),
            "east": pytest.approx(-0.1),
        }
        named, bounds, drives = await layers("query=net-11")
        assert [p["ssid"] for p in named] == ["net-11"]
        assert bounds["south"] == bounds["north"]
        # The filter chooses the drive; the drive is drawn whole.
        assert len(drives) == 1 and drives[0]["distance_m"] > 100
        strong, _bounds, _drives = await layers("min_rssi=-44")
        assert {p["ssid"] for p in strong} == {"net-0", "net-1", "net-2", "net-3", "net-4"}
        # Marking an observation "leave off the map" takes it off every layer.
        response = await client.patch(
            f"/v1/data/observations/{named[0]['id']}",
            json={"note": "", "review_status": "ignored", "map_excluded": True},
        )
        await _json(response)
        assert await layers("query=net-11") == ([], None, [])

    _with_data(tmp_path, body)


def test_a_view_across_the_180th_meridian_is_whole(tmp_path):
    rows = [
        (f"net-{i}", f"2026-10-13 00:00:{i:02d}", 10.0, (179.9995 + i * 1e-4 + 180) % 360 - 180)
        for i in range(10)
    ]

    async def body(client, receiver):
        await _upload(receiver, _csv(*rows))
        area = "south=9&west=179&north=11&east=-179"
        view = await _json(await client.get(f"/v1/data/map/view?{area}&zoom=12"))
        assert view["in_view"] == 10
        counted = await _json(await client.get(f"/v1/data/map/view?{area}&zoom=12&limit=3"))
        assert counted["in_view"] == 10
        (drive,) = (await _json(await client.get(f"/v1/data/map/tracks?{area}")))["items"]
        # About 11 m a step, and not once round the world.
        assert 95 <= drive["distance_m"] <= 102 and len(drive["segments"]) == 1
        # The page opens on this rectangle, not on the whole world.
        summary = await _json(await client.get("/v1/data/map/summary"))
        assert summary["bounds"]["west"] == pytest.approx(179.9995)
        assert summary["bounds"]["east"] == pytest.approx(-179.9996)

    _with_data(tmp_path, body)


def test_a_drive_along_the_180th_meridian_stays_there(tmp_path):
    """Records of one second lie on both sides of it: their average does not."""
    rows = [
        (f"net-{i}", f"2026-10-13 00:0{i // 60}:{i % 60:02d}", 10.0 + i * 1e-4, side * 179.99999)
        for i in range(120)
        for side in (1, -1)
    ]

    async def body(client, receiver):
        await _upload(receiver, _csv(*rows))
        area = "south=9&west=179&north=11&east=-179"
        (drive,) = (await _json(await client.get(f"/v1/data/map/tracks?{area}")))["items"]
        assert all(abs(lon) > 179.9 for line in drive["segments"] for _lat, lon in line)
        assert drive["distance_m"] == pytest.approx(1323, rel=0.02)

    _with_data(tmp_path, body)


def test_drives_are_the_newest_with_something_in_view(tmp_path):
    def drive(hour: int, lat: float) -> bytes:
        return _csv(
            *(
                (f"d{hour}-{i}", f"2026-10-13 {hour:02d}:00:{i:02d}", lat + i * 1e-4, -30.0)
                for i in range(20)
            )
        )

    async def body(client, receiver):
        for hour, lat in ((1, 10.0), (2, 10.1), (3, 20.0), (4, 10.2)):
            await _upload(receiver, drive(hour, lat))
        area = "south=9.9&west=-31&north=10.5&east=-29"
        found = await _json(await client.get(f"/v1/data/map/tracks?{area}"))
        assert found["more"] is False
        # Newest first, and not the one that is somewhere else.
        starts = [entry["segments"][0][0] for entry in found["items"]]
        assert starts == [[10.2, -30.0], [10.1, -30.0], [10.0, -30.0]]
        assert all(
            set(entry) == {"upload_id", "received_at", "distance_m", "segments"}
            for entry in found["items"]
        )
        assert [entry["distance_m"] for entry in found["items"]] == [211, 211, 211]
        newest = await _json(await client.get(f"/v1/data/map/tracks?{area}&limit=1"))
        assert newest == {"items": found["items"][:1], "more": True}
        # A node that uploads while it is parked on the same road is no drive,
        # and does not push one out of the answer.
        for minute in range(3):
            parked = [
                (f"p{i}", f"2026-10-13 09:0{minute}:{i:02d}", 10.2 + i % 3 * 2e-5, -30.0)
                for i in range(20)
            ]
            await _upload(receiver, _csv(*parked))
        assert await _json(await client.get(f"/v1/data/map/tracks?{area}&limit=1")) == newest

    _with_data(tmp_path, body)


@pytest.mark.parametrize("why", ["one stray position", "no times"])
def test_an_upload_without_a_line_takes_no_drives_place(tmp_path, monkeypatch, why):
    def parked(minute: int) -> bytes:
        rows = []
        for i in range(20):
            lat = 10.0 + i % 3 * 2e-5
            if why == "no times":
                lat = 10.0 + i * 1e-4
            elif i == minute:
                lat = 10.005
            when = "" if why == "no times" else f"2026-10-13 09:0{minute}:{i:02d}"
            rows.append((f"p{i}", when, lat, -30.0))
        return _csv(*rows)

    async def body(client, receiver):
        road = [(f"d{i}", f"2026-10-13 01:00:{i:02d}", 10.0 + i * 1e-4, -30.0) for i in range(20)]
        await _upload(receiver, _csv(*road))
        for minute in range(4):
            await _upload(receiver, parked(minute))
        url = "/v1/data/map/tracks?south=9.9&west=-31&north=10.5&east=-29&limit=1"
        found = await _json(await client.get(url))
        assert [drive["distance_m"] for drive in found["items"]] == [211]
        assert found["more"] is False
        # It does not look through every such upload there is, and says so.
        monkeypatch.setattr("wardrive_receiver.database.DRIVE_CANDIDATES", 3)
        assert await _json(await client.get(url)) == {"items": [], "more": True}

    _with_data(tmp_path, body)


def test_working_out_drives_never_takes_the_last_worker(tmp_path, monkeypatch):
    async def body(client, receiver):
        await _upload(receiver, _many_positions(12))
        go_on = threading.Event()
        begun = []
        real = receiver.database.map_tracks_sync

        def slow(**asked):
            begun.append(asked)
            go_on.wait(20)
            return real(**asked)

        monkeypatch.setattr(receiver.database, "map_tracks_sync", slow)
        url = f"/v1/data/map/tracks?{AREA}"
        first = asyncio.create_task(client.get(url))
        second = asyncio.create_task(client.get(url))
        given_up = asyncio.create_task(client.get(url))
        try:
            async with asyncio.timeout(10):
                while not begun:
                    await asyncio.sleep(0.01)
                # Two such questions would leave no worker for this upload.
                await _upload(receiver)
                assert (await _json(await client.get("/v1/data/map/summary")))["total"] == 13
            assert len(begun) == 1
            given_up.cancel()
            await asyncio.sleep(0.1)
        finally:
            go_on.set()
        for asked in (first, second):
            assert len((await _json(await asked))["items"]) == 1
        # Nobody was left to read the third answer, so it was not worked out.
        assert (await _json(await client.get(url)))["more"] is False
        assert len(begun) == 3

    _with_data(tmp_path, body)


def test_names_that_ask_not_to_be_mapped_are_on_no_layer_but_in_the_lists(tmp_path):
    rows = [
        ("Harbour", "2026-10-13 00:00:00", 10.0, -30.0),
        ("Quay_nomap", "2026-10-13 00:00:01", 10.001, -30.0),
        ("Quay_OptOut", "2026-10-13 00:00:02", 10.002, -30.0),
    ]
    area = "south=9&west=-31&north=11&east=-29"

    async def body(client, receiver):
        await _upload(receiver, _csv(*rows))
        view = await _json(await client.get(f"/v1/data/map/view?{area}&zoom=12"))
        assert [p["ssid"] for p in view["items"]] == ["Harbour"]
        assert (await _json(await client.get("/v1/data/map/summary")))["total"] == 1
        # Neither in the counts nor as the reason to draw a drive. What is left
        # of this one is a single place, and no drive.
        for query in ("&query=Quay", ""):
            tracks = await _json(await client.get(f"/v1/data/map/tracks?{area}{query}"))
            assert tracks["items"] == []
        (session,) = (await _json(await client.get("/v1/data/sessions")))["items"]
        assert session["mapped_observations"] == 1
        assert (await _json(await client.get("/v1/data/stats")))["mapped_observations"] == 1
        # The operator's own record is whole.
        assert (await _json(await client.get("/v1/data/observations")))["total"] == 3

        async def exported(profile):
            asked = {"format": "json", "profile": profile, "filters": {}}
            if profile == "evidence":
                asked["confirm"] = "evidence"
            async with client.post("/v1/data/export", json=asked) as response:
                assert response.status == 200, await response.text()
                return response.headers["X-Export-Matched"], await response.text()

        matched, text = await exported("share_safe")
        assert matched == "1" and "10.0" in text
        matched, text = await exported("evidence")
        assert matched == "3" and "Quay_nomap" in text and "Quay_OptOut" in text

    _with_data(tmp_path, body)


def _wifi(*rows: tuple[str, str], kinds: tuple[str, ...] = ()) -> bytes:
    """An upload of ``(address, name)`` rows, a few metres and seconds apart."""
    lines = _many_positions(0).decode().splitlines()
    lines += [
        f"{mac},{name},[WPA2],2026-10-13 00:00:{i:02d},6,-50,{10 + i * 1e-4:.6f},-30.0,10,5,{kind}"
        for i, ((mac, name), kind) in enumerate(
            zip(rows, kinds or ["WIFI"] * len(rows), strict=True)
        )
    ]
    return ("\n".join(lines) + "\n").encode()


def test_a_network_that_asks_is_left_off_by_all_its_records(tmp_path):
    asked, other = "02:00:00:00:00:01", "02:00:00:00:00:02"

    async def body(client, receiver):
        async def shown():
            view = await _json(
                await client.get("/v1/data/map/view?south=9&west=-31&north=11&east=-29&zoom=12")
            )
            summary = await _json(await client.get("/v1/data/map/summary"))
            stats = await _json(await client.get("/v1/data/stats"))
            sessions = (await _json(await client.get("/v1/data/sessions")))["items"]
            assert view["in_view"] == summary["total"] == stats["mapped_observations"]
            assert view["in_view"] == sum(s["mapped_observations"] for s in sessions)
            wanted = {"format": "csv", "profile": "share_safe", "filters": {}}
            async with client.post("/v1/data/export", json=wanted) as response:
                matched = int(response.headers["X-Export-Matched"])
            return sorted((p["mac"] or "", p["ssid"] or "") for p in view["items"]), matched

        # Before its owner renamed it, and one record that came without a name.
        await _upload(receiver, _wifi((asked, "quay"), (asked, ""), (other, "harbour"), ("", "")))
        before = [("", ""), (asked, ""), (asked, "quay"), (other, "harbour")]
        assert await shown() == (before, 4)
        # The name arrives in another upload, with the address written otherwise,
        # beside a record that has such a name and no address at all.
        renamed = await _upload(receiver, _wifi((asked.lower(), "quay_nomap"), ("", "x_optout")))
        assert await shown() == ([("", ""), (other, "harbour")], 2)
        # In the operator's own lists nothing is missing.
        assert (await _json(await client.get("/v1/data/observations")))["total"] == 6
        # Nothing about it is stored: without the upload, the name is gone.
        response = await client.delete(
            f"/v1/data/uploads/{renamed.upload_id}", json={"confirm": renamed.upload_id}
        )
        await _json(response)
        assert await shown() == (before, 4)
        # Nor does it matter what else the same address was labelled as.
        labels = ((asked, "quay_nomap"), (asked, ""), (asked, ""), (other, ""))
        await _upload(receiver, _wifi(*labels, kinds=("WIFI", "", "BLE", "BLE")))
        assert await shown() == ([("", ""), (other, ""), (other, "harbour")], 3)

    _with_data(tmp_path, body)


@pytest.mark.parametrize("earlier", ["02-00-00-00-00-0a", "02000000000A", "0200.0000.000A"])
def test_an_address_that_an_earlier_release_stored_as_written_is_the_same_device(tmp_path, earlier):
    asked = "02:00:00:00:00:0A"

    async def body(client, receiver):
        await _upload(receiver, _wifi((asked, "")))
        with receiver.database._connect() as db:
            db.execute("UPDATE observations SET mac=?", (earlier,))
        await _upload(receiver, _wifi((asked, "")))
        devices = await _json(await client.get("/v1/data/devices"))
        assert [device["observations"] for device in devices["items"]] == [2]
        # Its owner says now that it is not to be mapped, which holds for every record of it.
        assert (await _json(await client.get("/v1/data/map/summary")))["total"] == 2
        await _upload(receiver, _wifi((asked, "quay_nomap")))
        assert (await _json(await client.get("/v1/data/map/summary")))["total"] == 0

    _with_data(tmp_path, body)


def test_made_up_technologies_cannot_make_a_view_too_large(tmp_path):
    lines = _many_positions(0).decode().replace(",Type", ",radioType").splitlines()
    lines += [
        f"02:00:00:00:{i // 256:02X}:{i % 256:02X},n,[WPA2],2026-10-13 00:00:00,6,-50,"
        f"10.0,-30.0,10,5,MADEUP{i}"
        for i in range(2100)
    ]

    async def body(client, receiver):
        await _upload(receiver, ("\n".join(lines) + "\n").encode())
        view = await _json(
            await client.get("/v1/data/map/view?south=9&west=-31&north=11&east=-29&zoom=12")
        )
        (cell,) = view["cells"]
        assert len(cell["radio_types"]) == map_layers.MAX_CELL_LABELS
        assert sum(cell["radio_types"].values()) == cell["count"] == view["in_view"] == 2100
        stats = await _json(await client.get("/v1/data/stats"))
        assert len(stats["radio_types"]) == 100
        assert sum(stats["radio_types"].values()) == 2100

    _with_data(tmp_path, body)


def test_a_search_finds_what_was_typed(tmp_path):
    rows = [
        (name, f"2026-10-13 00:00:0{i}", 10.0, -30.0)
        for i, name in enumerate(["Quay_east", "Quayside", "100% open", "1000 open", "back\\slash"])
    ]

    async def body(client, receiver):
        await _upload(receiver, _csv(*rows))
        for typed, names in (
            ("quay_", {"Quay_east"}),
            ("quay", {"Quay_east", "Quayside"}),
            ("100%25", {"100% open"}),
            ("back%5C", {"back\\slash"}),
            ("%25", {"100% open"}),
        ):
            found = await _json(await client.get(f"/v1/data/observations?query={typed}"))
            assert {o["ssid"] for o in found["items"]} == names, typed
            devices = await _json(await client.get(f"/v1/data/devices?query={typed}"))
            assert devices["total"] == len(names), typed
        assert (await _json(await client.get("/v1/data/uploads?query=%25")))["total"] == 0
        assert (await _json(await client.get("/v1/data/uploads?query=North")))["total"] == 1

    _with_data(tmp_path, body)


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ("limit=0", "invalid_limit"),
        ("limit=2001", "invalid_limit"),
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
        response = await client.get(f"/v1/data/map/view?{AREA}&zoom=9&{query}")
        assert (await _json(response, 400)) == {"error": code}
        if code == "invalid_limit":
            response = await client.get(f"/v1/data/map/tracks?{AREA}&{query.replace('2001', '21')}")
            assert (await _json(response, 400)) == {"error": code}
        else:
            response = await client.get(f"/v1/data/map/summary?{query}")
            assert (await _json(response, 400)) == {"error": code}

    _with_data(tmp_path, body)


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ("zoom=9", "invalid_area"),
        ("south=1&west=1&north=2&zoom=9", "invalid_area"),
        ("south=2&west=1&north=1&east=2&zoom=9", "invalid_area"),
        ("south=1&west=1&north=1&east=2&zoom=9", "invalid_area"),
        ("south=1&west=2&north=2&east=2&zoom=9", "invalid_area"),
        ("south=-91&west=1&north=2&east=2&zoom=9", "invalid_area"),
        ("south=1&west=-181&north=2&east=2&zoom=9", "invalid_area"),
        ("south=nan&west=1&north=2&east=2&zoom=9", "invalid_area"),
        ("south=1e0&west=1&north=2&east=2&zoom=9", "invalid_area"),
        ("south=1.0000001&west=1&north=2&east=2&zoom=9", "invalid_area"),
        (AREA, "invalid_zoom"),
        (f"{AREA}&zoom=0", "invalid_zoom"),
        (f"{AREA}&zoom=20", "invalid_zoom"),
        (f"{AREA}&zoom=9.5", "invalid_zoom"),
        (f"{AREA}&south=1&zoom=9", "invalid_filter"),
    ],
)
def test_a_view_must_say_which_area_and_how_close(tmp_path, query, code):
    async def body(client, _receiver):
        response = await client.get(f"/v1/data/map/view?{query}")
        assert (await _json(response, 400)) == {"error": code}

    _with_data(tmp_path, body)


# What a compiled statement does to a cursor that moves it or reads through it.
_CURSOR_WORK = frozenset(
    ("Column", "FinishSeek", "Last", "Next", "NotExists", "Prev", "Rewind", "RowData", "SeekRowid")
)


def _record_cursors(db, sql):
    """The cursors through which a statement really reads the wide rows.

    The plan is not enough. SQLite before 3.55 does not call an index covering
    when a column is named only in the index's own condition, and opens the
    records beside it, but it leaves every read of them out. The compiled
    statement shows that, and the versions agree about it.
    """
    root = db.execute("SELECT rootpage FROM sqlite_schema WHERE name='observations'").fetchone()[0]
    steps = [tuple(row)[1:4] for row in db.execute(f"EXPLAIN {sql}")]
    opened = {cursor for name, cursor, page in steps if name == "OpenRead" and page == root}
    return {cursor for name, cursor, _ in steps if name in _CURSOR_WORK and cursor in opened}


def test_the_map_reads_its_own_indexes_and_not_the_records(tmp_path):
    """On a large collection the wide rows must stay unread."""

    async def body(_client, receiver):
        await _upload(receiver, _many_positions(12))
        area = map_layers.Area(51, -1, 52, 1)

        def plans():
            seen = []
            with receiver.database._read() as db, pytest.MonkeyPatch.context() as patch:
                db.set_trace_callback(seen.append)
                patch.setattr(receiver.database, "_read", lambda: contextlib.nullcontext(db))
                try:
                    receiver.database.map_summary_sync(radio_type="WIFI", since="2026-10-01")
                    receiver.database.map_summary_sync(review_status="reviewed")
                    receiver.database.map_view_sync(area, 9, limit=5, radio_type="WIFI")
                    receiver.database.map_view_sync(area, 9, limit=5, detection_category="X")
                    receiver.database.map_view_sync(area, 9, limit=5, upload_id="a" * 32)
                    receiver.database.map_view_sync(area, 9, limit=5, query="net")
                    receiver.database.map_tracks_sync(area, limit=5, radio_type="WIFI")
                    receiver.database.map_sessions_sync()
                    receiver.database.stats_sync()
                finally:
                    db.set_trace_callback(None)
                asked = [sql for sql in seen if "FROM observations INDEXED BY idx_obs_map" in sql]
                return [
                    (
                        sql,
                        [row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}")],
                        _record_cursors(db, sql),
                    )
                    for sql in asked
                ]

        found = await receiver.read(plans)
        assert len(found) == 14
        for sql, plan, records in found:
            reads = [step for step in plan if step.startswith(("SCAN", "SEARCH"))]
            # Which networks ask to be left off is worked out once, not again
            # for every record.
            assert any("INDEX idx_obs_key_opted_out" in step for step in reads), plan
            assert any("INDEX idx_obs_key " in step for step in reads), plan
            assert "CORRELATED LIST" not in " ".join(plan)
            # The single observations themselves are read, once it is known
            # that they are few, and so are those a text search has to look
            # through; everything else, the networks to leave off included, is
            # answered from the indexes.
            single, searched = "substr(ssid" in sql, "raw_json LIKE" in sql
            assert any("idx_obs_map_" in step for step in reads), plan
            assert len(records) == (single or searched), (sql, plan)
            whole = [step for step in reads if "observations" in step and "INDEX" not in step]
            assert whole == (["SEARCH observations USING INTEGER PRIMARY KEY (rowid=?)"] * searched)

    _with_data(tmp_path, body)


def test_the_devices_page_probes_an_index_for_each_device(tmp_path):
    """It read every record of a technology for each device: minutes on a large index."""

    async def body(client, receiver):
        signals = [(" 02:00:00:00:00:0a ", -70, 1), ("02:00:00:00:00:0A", -50, 2)]
        lines = _many_positions(3).decode().splitlines() + [
            f"{mac},,[WPA2],2026-10-14 00:00:0{second},6,{rssi},,,,,WIFI"
            for mac, rssi, second in signals
        ]
        await _upload(receiver, ("\n".join(lines) + "\n").encode())
        listed = await _json(await client.get("/v1/data/devices"))
        assert listed["total"] == 4
        # The same address however it was written, with its newest signal and trend.
        device = listed["items"][0]
        assert (device["observations"], device["latest_rssi"], device["rssi_trend"]) == (2, -50, 20)
        profile = await _json(
            await client.get("/v1/data/devices/profile?technology=WIFI&address=02:00:00:00:00:0a")
        )
        assert (profile["summary"]["observations"], profile["summary"]["rssi_trend"]) == (2, 20)

        def plan():
            seen = []
            with receiver.database._read() as db:
                db.set_trace_callback(seen.append)
                with pytest.MonkeyPatch.context() as patch:
                    patch.setattr(receiver.database, "_read", lambda: contextlib.nullcontext(db))
                    receiver.database.device_profiles_sync()
                db.set_trace_callback(None)
                (sql,) = [sql for sql in seen if "latest_rssi" in sql]
                return [row[3] for row in db.execute(f"EXPLAIN QUERY PLAN {sql}")]

        probes = [step for step in await receiver.read(plan) if step.startswith("SEARCH one")]
        assert len(probes) == 2
        assert all("idx_obs_key (<expr>=? AND technology=?)" in step for step in probes)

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
