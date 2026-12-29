"""The record of each device is what was observed of it, whatever is stored, deleted or kept."""

from __future__ import annotations

import itertools
import json
import random
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from service_helpers import make_config, run

from wardrive_receiver import categories, devices, phone
from wardrive_receiver.classification import SHIPPED_RULES, classify, load_rules
from wardrive_receiver.database import CATEGORY_ALIASES, DEVICE_ORDERS, WardriveDatabase
from wardrive_receiver.schema import device_key
from wardrive_receiver.service.receiver import Receiver

NETWORK, FIXED, MADE_UP = "02:00:00:00:00:01", "0C:00:00:00:00:02", "5E:00:00:00:00:03"
FAR = float("inf")


def _wifi(mac=NETWORK, name="Net", when="2026-10-01T10:00:00Z", rssi=-60, **more):
    return {"Type": "WIFI", "MAC": mac, "SSID": name, "RSSI": rssi, "FirstSeen": when, **more}


def _ble(mac=FIXED, kind="public", when="2026-10-01T10:00:00Z", rssi=-70, **more):
    return {
        "Type": "BLE",
        "MAC": mac,
        "addressType": kind,
        "RSSI": rssi,
        "FirstSeen": when,
        **more,
    }


@pytest.fixture
def database(tmp_path) -> WardriveDatabase:
    database = WardriveDatabase(tmp_path / "wardrive.sqlite3")
    database.initialize_sync()
    return database


def _store(database, number, rows, received="2026-10-02T00:00:00+00:00", source="Van"):
    metadata = {
        "submission_id": f"{number:032x}",
        "format": "json",
        "received_at": received,
        "source_id": source.lower(),
        "source_name": source,
    }
    payload = json.dumps(rows).encode()
    return database.ingest_upload_sync(payload, metadata, f"incoming/{number}")


def _delete(database, number, **more):
    assert database.delete_rows_sync(f"{number:032x}", FAR, **more)
    assert database.delete_upload_sync(f"{number:032x}")


def _of(database, mac, technology="WIFI"):
    found = database.device_profile_sync(mac, technology)
    return None if found is None else found["summary"]


def _records(database):
    with sqlite3.connect(database.path) as db:
        names = [f"round({n},6)" if n == "rssi_sum" else n for n in devices._FIELDS]
        return db.execute(
            f"SELECT technology,address_key,{','.join(names)} FROM devices ORDER BY 1,2"
        ).fetchall()


def test_a_record_is_all_that_was_observed_of_a_device(database):
    _store(database, 1, [_wifi(rssi=-70), _wifi(when="2026-10-01T12:00:00Z", rssi=-50)])
    _store(
        database,
        2,
        [
            _wifi(mac="020000000001", when="2026-09-30T08:00:00Z", rssi=-80, name="Old"),
            _wifi(when="2026-10-01T11:00:00Z", rssi=None),
        ],
        source="Desk",
    )
    found = database.device_profile_sync(NETWORK.lower(), "wifi")
    one = found["summary"]
    assert (one["observations"], one["sessions"]) == (4, 2)
    assert one["first_seen"].startswith("2026-09-30T08:00")
    assert one["last_seen"].startswith("2026-10-01T12:00")
    assert (one["min_rssi"], one["max_rssi"], one["first_rssi"], one["latest_rssi"]) == (
        -80,
        -50,
        -80,
        -50,
    )
    assert one["average_rssi"] == pytest.approx(-200 / 3)
    assert one["rssi_trend"] == 30
    # The name it was heard with last, in whatever order the uploads came.
    assert (one["name"], one["group"], one["level"]) == ("Net", "networks", "moderate")
    assert [(s["name"], s["observations"]) for s in found["sources"]] == [("Van", 2), ("Desk", 2)]
    assert len(found["history"]) == 4


def test_an_upload_that_is_deleted_is_taken_out_of_the_records(database):
    _store(database, 1, [_wifi(), _wifi(mac="02:00:00:00:00:09")])
    before = _records(database)
    _store(
        database,
        2,
        [_wifi(name="Secret", rssi=-10, when="2026-10-05T10:00:00Z"), _ble(name="Only here")],
    )
    assert _of(database, NETWORK)["name"] == "Secret"
    _delete(database, 2)
    assert _records(database) == before
    # Nor is it still in the file.
    database.empty_log_sync()
    assert b"Secret" not in database.path.read_bytes()
    _delete(database, 1)
    assert _records(database) == []


def test_whatever_is_stored_and_deleted_the_records_are_what_a_new_index_would_have(tmp_path):
    rnd = random.Random(7)
    macs = [f"02:00:00:00:01:{n:02X}" for n in range(12)]
    kinds = ["", "FLOCK", "AIRTAG", "IBEACON"]
    ids = itertools.count(1)
    uploads = {}
    database = WardriveDatabase(tmp_path / "one.sqlite3")
    database.initialize_sync()
    for _ in range(40):
        if uploads and rnd.random() < 0.4:
            number = rnd.choice(sorted(uploads))
            del uploads[number]
            _delete(database, number)
            continue
        number = next(ids)
        uploads[number] = [
            _wifi(
                mac=rnd.choice(macs),
                name=rnd.choice(["", "A", "B"]),
                rssi=rnd.choice([None, -40, -60, -80]),
                # No two at the same time: then which was last is not known.
                when=f"2026-10-01T{number % 24:02}:{number // 24:02}:{row:02}Z",
                detectionCategory=rnd.choice(kinds),
            )
            for row in range(rnd.randint(1, 30))
        ]
        _store(database, number, uploads[number])
    anew = WardriveDatabase(tmp_path / "two.sqlite3")
    anew.initialize_sync()
    for number, rows in uploads.items():
        _store(anew, number, rows)
    assert _records(database) == _records(anew) != []
    # And so has one that is made from the observations of an earlier release.
    with sqlite3.connect(database.path) as db:
        db.execute("UPDATE meta SET value='9' WHERE key='schema_version'")
        db.execute("DROP TABLE heard")
        db.execute("DROP TABLE devices")
    database.initialize_sync()
    assert _records(database) == _records(anew)


def test_a_large_upload_is_taken_in_in_parts(database, monkeypatch):
    monkeypatch.setattr(devices, "_AT_ONCE", 3)
    rows = [_wifi(mac=f"02:00:00:00:02:{n % 7:02X}", rssi=-40 - n % 5) for n in range(50)]
    _store(database, 1, rows)
    in_parts = _records(database)
    assert sum(row[5] for row in in_parts) == 50 and len(in_parts) == 7
    assert {row[6] for row in in_parts} == {1}  # One upload, however many parts.
    _delete(database, 1)
    monkeypatch.undo()
    _store(database, 1, rows)
    assert _records(database) == in_parts


@pytest.mark.parametrize(
    ("row", "is_kept"),
    [
        (_wifi(), True),
        (_wifi(name=""), False),  # Says of itself that it was made up.
        (_wifi(mac="00:00:5E:00:53:01", name=""), True),
        (_wifi(name="Net_nomap"), False),
        (_ble(), True),
        (_ble(mac=MADE_UP, kind="random"), False),
        (_ble(mac=MADE_UP, kind="", Name="Phone"), False),
    ],
)
def test_what_lasts_is_remembered_when_the_time_of_its_upload_is_up(database, row, is_kept):
    _store(database, 1, [row], received="2026-10-02T00:00:00+00:00")
    before = _of(database, row["MAC"], row["Type"])
    assert before["is_lasting"] is is_kept
    _delete(database, 1, is_remembered=True)
    now = database.device_profile_sync(row["MAC"], row["Type"])
    assert (now is not None) is is_kept
    if is_kept:
        assert now["summary"] == before and now["history"] == []
        assert [source["name"] for source in now["sources"]] == [None]
        # It goes on with what is heard next, and is taken for the same device.
        _store(database, 2, [row | {"FirstSeen": "2026-12-01T00:00:00Z"}])
        again = _of(database, row["MAC"], row["Type"])
        assert (again["observations"], again["first_seen"]) == (2, before["first_seen"])
        # Deleting that one takes back only what it said.
        _delete(database, 2)
        assert _of(database, row["MAC"], row["Type"]) == before
        late = datetime(2026, 10, 2, 0, 0, 1, tzinfo=UTC)
        assert database.forget_devices_sync(late - timedelta(seconds=2), FAR)
        assert _of(database, row["MAC"], row["Type"]) == before
        assert database.forget_devices_sync(late, FAR)
    assert _records(database) == []


def test_a_network_that_begins_to_ask_is_not_remembered_any_more(database):
    _store(database, 1, [_wifi()])
    _delete(database, 1, is_remembered=True)
    assert _of(database, NETWORK)["is_lasting"]
    _store(database, 2, [_wifi(name="Net_nomap")])
    assert _of(database, NETWORK)["observations"] == 1
    _delete(database, 2, is_remembered=True)
    assert _records(database) == []


def test_no_more_are_remembered_than_there_is_room_for(database):
    for number in range(1, 6):
        _store(
            database,
            number,
            [_wifi(mac=f"02:00:00:00:03:0{number}")],
            received=f"2026-10-0{number}T00:00:00+00:00",
        )
        _delete(database, number, is_remembered=True)
    with database._connect() as db:
        assert devices.forget_past(db, "2026-01-01", 10, most=2) == 3
    assert [row[1][-1] for row in _records(database)] == ["4", "5"]


def test_devices_are_found_by_kind_and_time(database):
    _store(
        database,
        1,
        [
            _wifi(),
            _wifi(mac="02:00:00:00:00:04", detectionCategory="FLOCK"),
            _ble(detectionCategory="AIRTAG", when="2026-10-03T10:00:00Z"),
            _ble(mac=MADE_UP, detectionCategory="SOMETHING_NEW"),
        ],
    )

    def found(**filters):
        page = database.device_profiles_sync(**filters)
        assert page["total"] == len(page["items"])
        return [item["mac"] for item in page["items"]]

    assert found()[0] == FIXED
    assert found(group="cameras") == ["02:00:00:00:00:04"]
    assert found(group="trackers", since="2026-10-03") == [FIXED]
    assert found(group="networks", since="2026-10-03") == []
    assert found(group="trackers", until="2026-10-02") == []
    listed = database.list_observations_sync(group="cameras")
    assert [item["mac"] for item in listed["items"]] == ["02:00:00:00:00:04"]
    counts = database.stats_sync()
    assert sum(counts["groups"].values()) == counts["observations"] == counts["devices"] == 4


def test_every_kind_there_is_has_a_group():
    known = set(categories.GROUP_OF)
    assert set(categories.GROUP_OF.values()) == set(categories.GROUPS) - {categories.UNKNOWN}
    nameless = {"OTHER", "UNCLASSIFIED"}
    assert set(CATEGORY_ALIASES.values()) - nameless <= known
    assert known >= phone._KINDS_AS_THEY_ARE
    assert set(phone._KINDS_OF_OURS.values()) - nameless <= known
    assert {rule["category"] for rule in load_rules(SHIPPED_RULES)} - nameless <= known
    radios = "WIFI BLUETOOTH BLE CELLULAR ZIGBEE THREAD LORA ADS_B ISM AIS APRS"
    by_radio = {classify({}, radio, "").category for radio in radios.split()}
    assert by_radio | nameless == categories.BY_RADIO
    assert by_radio <= known


def test_a_device_is_taken_for_what_somebody_named_it(database):
    """Also if that is a guess: whoever looks for cameras is to find it, and to see it is one."""
    _store(database, 1, [_ble()])
    finding = {"event": "device", "time": 1_780_000_000_000, "radio": "BLUETOOTH_LE"}
    finding |= {"level": "HIGH", "kind": "RING_DOORBELL", "address": FIXED}
    _store(
        database,
        2,
        {
            "format": phone.FORMAT,
            "version": 1,
            "detector": next(iter(phone.DETECTORS)),
            "findings": [finding],
        },
    )
    one = _of(database, FIXED, "BLE")
    assert (one["group"], one["level"], one["observations"]) == ("cameras", "weak", 2)
    assert one["detection_categories"] == "BLE_DEVICE,RING_DOORBELL"


def test_only_a_person_confirms():
    assert [categories.level(sure) for sure in (0, 0.59, 0.6, 0.96)] == [
        "weak",
        "weak",
        "moderate",
        "strong",
    ]
    assert categories.level(0, "confirmed") == "confirmed"


def _receiver(tmp_path, days):
    config = make_config(tmp_path)
    storage = replace(config.storage, retention_days=1, remember_devices_days=days)
    return Receiver(replace(config, storage=storage))


@pytest.mark.parametrize("days", [0, 30])
def test_retention_remembers_as_long_as_it_was_told(tmp_path, days):
    async def scenario():
        receiver = _receiver(tmp_path, days)
        await receiver.start()
        try:
            payload = json.dumps([_wifi(), _ble(mac=MADE_UP, kind="random")]).encode()
            result = await receiver.add_file(payload, actor="somebody")
            assert result.records == 2
            now = datetime.now(UTC)
            assert (await receiver.purge_expired(now + timedelta(days=2)))["complete"]
            left = [row[1] for row in _records(receiver.database)]
            assert left == ([device_key(NETWORK)] if days else [])
            if days:
                # Also in an index that is made anew: the archive does not have it any more.
                await receiver.rebuild()
                await receiver._rebuilding
                assert receiver.rebuilt["state"] == "done"
                assert [row[1] for row in _records(receiver.database)] == left
                assert (await receiver.purge_expired(now + timedelta(days=31)))["complete"]
                assert _records(receiver.database) == []
        finally:
            await receiver.stop()

    run(scenario())


def test_what_an_administrator_deletes_is_not_remembered(tmp_path):
    async def scenario():
        receiver = _receiver(tmp_path, 30)
        await receiver.start()
        try:
            payload = json.dumps([_wifi()]).encode()
            result = await receiver.add_file(payload, actor="somebody")
            assert await receiver.delete_upload(result.upload_id)
            assert _records(receiver.database) == []
        finally:
            await receiver.stop()

    run(scenario())


def test_a_damaged_index_gives_what_can_be_read(database, tmp_path):
    old = tmp_path / "old.sqlite3"
    old.write_bytes(b"no database" * 1000)
    assert database.remember_devices_sync(old, datetime.now(UTC)) is False
    with sqlite3.connect(tmp_path / "older.sqlite3") as db:
        db.execute("CREATE TABLE uploads(upload_id TEXT)")
    assert database.remember_devices_sync(tmp_path / "older.sqlite3", datetime.now(UTC))


# -- maker, brand, model and the order ------------------------------------------------------


def _own_list(*rules):
    return {"id": "b" * 32, "kind": "classification_rules", "enabled": True, "entries": list(rules)}


OWN_RULE = {
    "id": "home.doorbell",
    "technology": "WIFI",
    "category": "CCTV",
    "confidence": 0.9,
    "brand": "Example",
    "model": "Bell 2",
    "match": [{"field": "SSID", "operator": "equals", "value": "bell"}],
}


def test_a_list_of_somebodys_own_names_brand_and_model(database):
    """The name is read from the list and not copied, so it goes when the list goes."""
    database.reload_lookup_lists_sync([_own_list(OWN_RULE)])
    _store(database, 1, [_wifi(name="bell"), _wifi("02:00:00:00:00:02")])
    first = database.device_profiles_sync(order="product")["items"][0]
    assert (first["mac"], first["brand"], first["model"]) == (NETWORK, "Example", "Bell 2")
    assert database.device_profiles_sync(query="bell 2")["total"] == 1
    assert database.device_profile_sync(NETWORK, "WIFI")["summary"]["model"] == "Bell 2"
    said = database.describe({"t": "wifi", "mac": NETWORK, "ssid_hex": b"bell".hex()})
    assert said["product"] == "Example Bell 2" and said["what"] == "CCTV"
    database.reload_lookup_lists_sync([])
    assert database.device_profiles_sync(query="bell 2")["total"] == 0
    assert database.device_profile_sync(NETWORK, "WIFI")["summary"]["brand"] is None


def test_a_device_has_its_maker_from_the_address_or_else_from_bluetooth(database):
    """An address that was made up says nothing of a maker. What the device sends may."""
    _store(
        database,
        1,
        [
            _wifi("64:FA:2B:00:00:01"),
            _ble(MADE_UP, "random", companyId="0x004C"),
            _ble("5E:00:00:00:00:09", "random"),
        ],
    )
    made = {row["mac"]: row["vendor_name"] for row in database.device_profiles_sync()["items"]}
    assert made["64:FA:2B:00:00:01"].startswith("Sagemcom")
    assert made[MADE_UP] == "Apple, Inc."
    assert not made["5E:00:00:00:00:09"]
    only = database.device_profiles_sync(maker="Apple, Inc.")
    assert [row["mac"] for row in only["items"]] == [MADE_UP] and only["total"] == 1
    assert database.stats_sync()["makers"]["Apple, Inc."] == 1


@pytest.mark.parametrize("order", sorted(DEVICE_ORDERS))
def test_every_order_shows_every_device_once(database, order):
    rows = [_wifi(f"02:00:00:00:00:{n:02X}", name=f"Net {n % 7}", rssi=-30 - n) for n in range(40)]
    _store(database, 1, [*rows, _ble()])
    seen = [
        row["mac"]
        for page in range(1, 6)
        for row in database.device_profiles_sync(page=page, page_size=10, order=order)["items"]
    ]
    assert len(seen) == len(set(seen)) == 41


def test_an_order_puts_what_is_unknown_last(database):
    _store(database, 1, [_wifi(), _wifi("64:FA:2B:00:00:01"), _wifi("02:00:00:00:00:02", name="")])
    items = database.device_profiles_sync(order="maker")["items"]
    assert items[0]["mac"] == "64:FA:2B:00:00:01"
    assert not database.device_profiles_sync(order="name")["items"][-1]["name"]


def test_a_number_that_is_no_signal_is_left_out_of_the_record(tmp_path):
    database = WardriveDatabase(tmp_path / "index.sqlite3")
    database.initialize_sync()
    rows = [
        {"Type": "WIFI", "MAC": "0C:00:00:00:00:01", "RSSI": value}
        for value in (1e308, 1e308, -60, -1e308, -1e308)
    ]
    about = {"submission_id": "a" * 32, "format": "json"}
    assert database.ingest_upload_sync(json.dumps(rows).encode(), about, "incoming/x") == 5
    (device,) = database.device_profiles_sync()["items"]
    assert (device["observations"], device["average_rssi"]) == (5, -60)
    assert (device["min_rssi"], device["max_rssi"]) == (-60, -60)
