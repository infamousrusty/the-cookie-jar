"""SQLite index and maintenance tests."""

import hashlib
import json
import time
from datetime import datetime

import hypothesis
import pytest
from hypothesis import strategies as st

from wardrive_receiver.database import WardriveDatabase, _timestamp, normalise_record

SAMPLE = (
    b"WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
    b"MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
    b"AA:BB:CC:DD:EE:FF,test-network,WIFI,2026-10-12 00:01:00,54.5,-1.1,-58,8\n"
    b"10:20:30:40:50:60,unnamed,BLE,2026-10-12 00:01:01,,, -83,\n"
)


def metadata(upload_id="a" * 32, payload=SAMPLE, expected_hash=None):
    return {
        "submission_id": upload_id,
        "received_at": "2026-10-12T00:02:00+00:00",
        "format": "csv",
        "content_type": "text/csv",
        "payload_sha256": expected_hash or hashlib.sha256(payload).hexdigest(),
        "payload_bytes": len(payload),
        "record_count": 2,
    }


def test_index_filters_and_annotations(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    meta = metadata()
    assert db.ingest_upload_sync(SAMPLE, meta, f"incoming/2026-10-12/{meta['submission_id']}") == 2
    assert db.stats_sync()["uploads"] == 1
    assert db.list_observations_sync(query="test-network")["total"] == 1
    assert db.list_observations_sync(radio_type="BLE")["total"] == 1
    assert db.list_observations_sync(has_gps=True)["total"] == 1
    assert db.map_summary_sync()["total"] == 1
    assert db.update_observation_sync(
        1, note="reviewed", review_status="interesting", map_excluded=True
    )
    assert db.get_observation_sync(1)["note"] == "reviewed"
    assert db.map_summary_sync() == {"total": 0, "bounds": None}
    assert db.audit_log_sync()["total"] == 1


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("2026-12-24T07:30:00-08:00", "2026-12-24T15:30:00+00:00"),
        ("2026-12-24T23:30:00.25+01:00", "2026-12-24T22:30:00.250000+00:00"),
        ("2026-12-24T15:30:00Z", "2026-12-24T15:30:00+00:00"),
        ("2026-12-24 15:30:00", "2026-12-24T15:30:00"),
        ("1797609600", "2026-12-18T16:00:00+00:00"),
        (1797609600.5, "2026-12-18T16:00:00.500000+00:00"),
        # Milliseconds, microseconds and nanoseconds.
        ("1797609600500", "2026-12-18T16:00:00.500000+00:00"),
        (1797609600500000, "2026-12-18T16:00:00.500000+00:00"),
        ("1797609600500000000", "2026-12-18T16:00:00.500000+00:00"),
        ("20261218", "2026-12-18T00:00:00"),
        (20261218, "2026-12-18T00:00:00"),
        ("20261218T160000Z", "2026-12-18T16:00:00+00:00"),
        ("2026-12-18 6:00:00", "2026-12-18T06:00:00"),
        ("2026/12/18 16:00:00", "2026-12-18T16:00:00"),
        # The first and the last moment that a clock can mean.
        ("631152000", "1990-01-01T00:00:00+00:00"),
        ("2099-12-31 23:59:59", "2099-12-31T23:59:59"),
    ],
)
def test_a_time_is_stored_in_one_form(given, stored):
    assert _timestamp(given) == stored


@pytest.mark.parametrize(
    "given",
    [
        *("", "  ", "yesterday", "12:30", "2026", "20261399", "nan", "1e400", "-1797609600"),
        # A clock that was never set.
        *("0", 0, "12", "1970-01-01 00:00:12", "631151999", "1989-12-31T23:59:59Z"),
        *("4102444800", "2100-01-01 00:00:00", "2099-12-31T23:30:00-01:00"),
        # No such moment in UTC.
        *("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-05:00"),
        *(None, True, [], {}),
    ],
)
def test_what_is_no_time_is_stored_as_none(given):
    assert _timestamp(given) is None


def test_a_long_text_where_a_time_should_be_takes_no_time():
    before = time.monotonic()
    assert _timestamp("a" + " " * 20_000 + "b") is None
    assert time.monotonic() - before < 1


@hypothesis.given(st.integers() | st.floats() | st.text(max_size=30) | st.datetimes().map(str))
def test_every_stored_time_is_one_that_a_clock_can_mean(value):
    stored = _timestamp(value)
    if stored is not None:
        assert 1990 <= datetime.fromisoformat(stored).year < 2100


def test_times_stored_with_an_offset_by_an_older_version_are_converted_once(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    given = [
        "2026-12-24T00:30:00-08:00",
        "2026-12-24T23:30:00-08:00",
        "2026-12-24T09:30:00+00:00",
        "2026-12-24T09:30:00",
        "2026-12-24",
        "9999-12-31T23:59:59-05:00",
        "some-day-06:00",
        None,
    ]
    rows = "".join(f"02:00:00:00:00:{i:02X},n,WIFI,,,,-58,8\n" for i in range(len(given)))
    payload = SAMPLE.split(b"AA:BB")[0] + rows.encode()
    db.ingest_upload_sync(payload, metadata(payload=payload), "incoming/2026-10-12/" + "a" * 32)
    with db._connect() as connection:
        connection.executemany(
            "UPDATE observations SET timestamp=? WHERE id=?",
            [(text, i) for i, text in enumerate(given, 1)],
        )
    assert db.canonicalise_observation_times_sync() == 2
    assert db.canonicalise_observation_times_sync() == 0
    stored = [db.get_observation_sync(i)["timestamp"] for i in range(1, len(given) + 1)]
    assert stored == ["2026-12-24T08:30:00+00:00", "2026-12-25T07:30:00+00:00", *given[2:]]
    # The day as the page asks for it in Los Angeles has both, and the two at 09:30.
    day = db.list_observations_sync(since="2026-12-24T08:00:00", until="2026-12-25T07:59:59.999999")
    assert day["total"] == 4


def test_hash_mismatch_flagged(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    meta = metadata(expected_hash="0" * 64)
    db.ingest_upload_sync(SAMPLE, meta, f"incoming/2026-10-12/{meta['submission_id']}")
    assert db.get_upload_sync(meta["submission_id"])["integrity_status"] == "hash_mismatch"
    assert db.stats_sync()["integrity_warnings"] == 1


def test_delete_upload_cascades_and_is_audited(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    meta = metadata()
    db.ingest_upload_sync(SAMPLE, meta, f"incoming/2026-10-12/{meta['submission_id']}")
    assert db.delete_upload_sync(meta["submission_id"])
    assert db.stats_sync()["observations"] == 0
    audit = db.audit_log_sync()["items"]
    assert len(audit) == 1 and audit[0]["action"] == "delete_upload"


def test_archive_restore_is_idempotent(tmp_path):
    archive_root = tmp_path / "archive"
    upload_id = "b" * 32
    folder = archive_root / "incoming" / "2026-10-12" / upload_id
    folder.mkdir(parents=True)
    (folder / "payload.csv").write_bytes(SAMPLE)
    meta = metadata(upload_id)
    (folder / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    db = WardriveDatabase(archive_root / "wardrive.sqlite")
    db.initialize_sync()
    assert db.restore_archive_sync(archive_root)["indexed"] == 1
    assert db.restore_archive_sync(archive_root)["indexed"] == 0
    assert db.stats_sync()["observations"] == 2


def test_archive_restore_verifies_and_flags_modified_payload(tmp_path):
    archive_root = tmp_path / "archive"
    upload_id = "c" * 32
    folder = archive_root / "incoming" / "2026-10-12" / upload_id
    folder.mkdir(parents=True)
    payload_path = folder / "payload.csv"
    payload_path.write_bytes(SAMPLE)
    meta = metadata(upload_id)
    (folder / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    db = WardriveDatabase(archive_root / "wardrive.sqlite")
    db.initialize_sync()
    assert db.restore_archive_sync(archive_root)["indexed"] == 1
    assert db.check_archive_sync(archive_root)["verified"] == 1
    payload_path.write_bytes(SAMPLE + b"\n")
    result = db.check_archive_sync(archive_root)
    assert (result["verified"], result["mismatched"], result["next"]) == (0, 1, None)
    assert db.get_upload_sync(upload_id)["integrity_status"] == "hash_mismatch"
    assert db.stats_sync()["integrity_warnings"] == 1


def test_archive_missing_flags_upload_without_deleting_observations(tmp_path):
    archive_root = tmp_path / "archive"
    upload_id = "d" * 32
    folder = archive_root / "incoming" / "2026-10-12" / upload_id
    folder.mkdir(parents=True)
    (folder / "payload.csv").write_bytes(SAMPLE)
    meta = metadata(upload_id)
    (folder / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    db = WardriveDatabase(archive_root / "wardrive.sqlite")
    db.initialize_sync()
    assert db.restore_archive_sync(archive_root)["indexed"] == 1
    import shutil

    shutil.rmtree(folder)
    for look in (db.check_archive_sync, db.restore_archive_sync):
        assert look(archive_root)["missing"] == 1
        assert db.get_upload_sync(upload_id)["integrity_status"] == "archive_missing"
    assert db.stats_sync()["observations"] == 2


def test_missing_payload_file_is_integrity_warning(tmp_path):
    archive_root = tmp_path / "archive"
    upload_id = "e" * 32
    folder = archive_root / "incoming" / "2026-10-12" / upload_id
    folder.mkdir(parents=True)
    meta = metadata(upload_id)
    (folder / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    db = WardriveDatabase(archive_root / "wardrive.sqlite")
    db.initialize_sync()
    db.ingest_upload_sync(SAMPLE, meta, f"incoming/2026-10-12/{upload_id}")
    result = db.restore_archive_sync(archive_root)
    assert result["failed"] == 1
    assert db.get_upload_sync(upload_id)["integrity_status"] == "payload_missing"
    assert db.check_archive_sync(archive_root)["missing"] == 1
    assert db.get_upload_sync(upload_id)["integrity_status"] == "payload_missing"


def test_search_matches_ble_service_and_manufacturer_data(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    payload = json.dumps(
        {
            "observations": [
                {
                    "Type": "BLE",
                    "MAC": "random-address",
                    "serviceUUIDs": ["12345678-1234-5678-1234-567812345678"],
                    "manufacturerData": "A1B2C3D4",
                    "serviceData": "ABCD0102",
                    "advertisingData": "DEADBEEF",
                    "addressType": "random",
                }
            ]
        }
    ).encode()
    upload_id = "f" * 32
    meta = metadata(upload_id, payload)
    meta["format"] = "json"
    db.ingest_upload_sync(payload, meta, f"incoming/2026-10-12/{upload_id}")
    assert db.list_observations_sync(query="12345678")["total"] == 1
    assert db.list_observations_sync(query="A1B2C3")["total"] == 1
    assert db.list_observations_sync(query="ABCD0102")["total"] == 1
    assert db.list_observations_sync(query="DEADBEEF")["total"] == 1
    assert db.list_observations_sync(query="random")["total"] == 1
    assert db.get_observation_sync(1)["advertising_data"] == "DEADBEEF"


def test_extended_technology_and_detection_categories_are_indexed_and_filterable(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    payload = json.dumps(
        {
            "observations": [
                {"Type": "ZigBee", "name": "environmental sensor"},
                {"Type": "Thread", "name": "thread border-router"},
                {"Type": "Matter", "name": "matter device"},
                {"Type": "Mesh Networks", "name": "mesh node"},
                {"Type": "ADS-B", "name": "aircraft broadcast"},
                {"Type": "BLE", "detectionCategory": "AirTag", "deviceName": "unknown-address"},
                {"Type": "FLOCK", "Radio": "WIFI", "name": "Penguin-1234567890"},
                {"Type": "Drone", "name": "Remote ID candidate"},
                {"Type": "Flipper Zero", "name": "unknown-address"},
                {"Type": "Meta", "name": "Ray-Ban Meta"},
                {"Type": "FMNA", "name": "Find My accessory"},
            ]
        }
    ).encode()
    upload_id = "a1" * 16
    meta = metadata(upload_id, payload)
    meta["format"] = "json"
    assert db.ingest_upload_sync(payload, meta, f"incoming/2026-10-12/{upload_id}") == 11
    assert db.list_observations_sync(radio_type="ZIGBEE")["total"] == 1
    assert db.list_observations_sync(radio_type="THREAD")["total"] == 1
    assert db.list_observations_sync(radio_type="MATTER")["total"] == 1
    assert db.list_observations_sync(radio_type="MESH")["total"] == 1
    assert db.list_observations_sync(radio_type="ADS_B")["total"] == 1
    assert db.list_observations_sync(detection_category="AIRTAG")["total"] == 1
    assert db.list_observations_sync(detection_category="FLOCK")["total"] == 1
    assert db.list_observations_sync(detection_category="DRONE_REMOTE_ID")["total"] == 1
    assert db.list_observations_sync(detection_category="FLIPPER_ZERO")["total"] == 1
    assert db.list_observations_sync(detection_category="META_SMART_GLASSES")["total"] == 1
    assert db.list_observations_sync(detection_category="FMNA_TRACKER")["total"] == 1
    assert db.stats_sync()["radio_types"]["UNKNOWN"] >= 1
    assert db.stats_sync()["detection_categories"]["AIRTAG"] == 1
    assert db.get_observation_sync(6)["raw"]["detectionCategory"] == "AirTag"


def test_schema_migration_backfills_category_without_losing_annotations(tmp_path):
    import sqlite3

    path = tmp_path / "wardrive.sqlite"
    db = WardriveDatabase(path)
    db.initialize_sync()
    payload = json.dumps({"observations": [{"Type": "AirTag", "name": "unknown-address"}]}).encode()
    upload_id = "b2" * 16
    meta = metadata(upload_id, payload)
    meta["format"] = "json"
    db.ingest_upload_sync(payload, meta, f"incoming/2026-10-12/{upload_id}")
    db.update_observation_sync(
        1, note="keep this annotation", review_status="interesting", map_excluded=True
    )
    # Simulate the v2 schema, which had no detection_category column and could mistake
    # the device label for a transport type.
    with sqlite3.connect(path) as conn:
        for index in ("idx_obs_category", "idx_obs_map_area", "idx_obs_map_drive"):
            conn.execute(f"DROP INDEX IF EXISTS {index}")
        conn.execute("ALTER TABLE observations DROP COLUMN detection_category")
        conn.execute("UPDATE observations SET radio_type='AIRTAG'")
        conn.execute("UPDATE meta SET value='3' WHERE key='schema_version'")
    db.initialize_sync()
    # Migration is resumable and intentionally processed in bounded batches.
    while True:
        batch = db.backfill_category_batch_sync(1)
        if batch["done"]:
            break
    result = db.get_observation_sync(1)
    assert result["detection_category"] == "AIRTAG"
    assert result["radio_type"] == "UNKNOWN"
    assert result["note"] == "keep this annotation"
    assert result["review_status"] == "interesting"
    assert result["map_excluded"] == 1


def test_all_requested_aliases_normalise_to_expected_filters(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    observations = [
        {"Type": "WiFi", "name": "ap"},
        {"Type": "Bluetooth", "name": "classic"},
        {"Type": "BLE", "name": "ble"},
        {"Type": "ZigBee", "name": "zigbee"},
        {"Type": "Thread", "name": "thread"},
        {"Type": "Matter", "name": "matter"},
        {"Type": "Mesh Networks", "name": "mesh"},
        {"Type": "LoRa", "name": "lora"},
        {"Type": "ADS-B", "name": "aircraft"},
        {"Type": "BLE", "detectionCategory": "AirTag", "name": "tracker"},
        {"Type": "BLE", "detectionCategory": "FNMA", "name": "fmna tracker"},
        {"Type": "BLE", "detectionCategory": "DULT Trackers", "name": "dult tracker"},
        {"Type": "BLE", "detectionCategory": "iBeacon", "name": "beacon"},
        {"Type": "BLE", "detectionCategory": "SmartTags", "name": "tag"},
        {"Type": "BLE", "detectionCategory": "FlipperZero", "name": "multi-tool"},
        {"Type": "BLE", "detectionCategory": "Skimmer", "name": "suspect"},
        {"Type": "BLE", "detectionCategory": "Axon", "name": "camera"},
        {"Type": "BLE", "detectionCategory": "Meta", "name": "glasses"},
        {"Type": "BLE", "detectionCategory": "nyanBox", "name": "badge"},
        {"Type": "BLE", "detectionCategory": "Other Biscuits", "name": "node"},
        {"Type": "BLE", "detectionCategory": "Meshtastic radios", "name": "radio"},
        {"Type": "FLOCK", "Radio": "WIFI", "name": "Penguin-1234567890"},
        {"Type": "Drone", "name": "Remote ID candidate"},
    ]
    payload = json.dumps({"observations": observations}).encode()
    upload_id = "c3" * 16
    meta = metadata(upload_id, payload)
    meta["format"] = "json"
    assert db.ingest_upload_sync(payload, meta, f"incoming/2026-10-12/{upload_id}") == len(
        observations
    )

    for radio in (
        "WIFI",
        "BLUETOOTH",
        "BLE",
        "ZIGBEE",
        "THREAD",
        "MATTER",
        "MESH",
        "LORA",
        "ADS_B",
    ):
        assert db.list_observations_sync(radio_type=radio)["total"] >= 1, radio
    for category in (
        "AIRTAG",
        "FMNA_TRACKER",
        "DULT_TRACKER",
        "IBEACON",
        "SMARTTAG",
        "FLIPPER_ZERO",
        "SKIMMER_SUSPECT",
        "AXON",
        "META_SMART_GLASSES",
        "NYANBOX",
        "BISCUIT",
        "MESHTASTIC",
        "FLOCK",
        "DRONE_REMOTE_ID",
    ):
        assert db.list_observations_sync(detection_category=category)["total"] >= 1, category


def test_unknown_source_fields_are_preserved_and_searchable(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    source = {
        "Type": "BLE",
        "futureSourceField": {"model": "new-signature", "version": 9},
        "manufacturerData": "C0FFEE",
        "addressType": "random",
    }
    payload = json.dumps({"detections": [source]}).encode()
    upload_id = "d4" * 16
    meta = metadata(upload_id, payload)
    meta["format"] = "json"
    db.ingest_upload_sync(payload, meta, f"incoming/2026-10-12/{upload_id}")
    assert db.list_observations_sync(query="new-signature")["total"] == 1
    item = db.get_observation_sync(1)
    assert item["raw"]["futureSourceField"] == {"model": "new-signature", "version": 9}
    assert item["manufacturer_data"] == "C0FFEE"
    assert item["address_type"] == "random"


def test_same_database_path_operations_are_serialized_across_instances(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "wardrive.sqlite"
    db1 = WardriveDatabase(path)
    db2 = WardriveDatabase(path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit((db1 if i % 2 else db2).initialize_sync) for i in range(16)]
        for future in futures:
            future.result()
    assert db1.stats_sync()["uploads"] == 0


@pytest.mark.parametrize(
    ("row", "found"),
    [
        pytest.param(
            {
                "type": "DATA:AP",
                "data": {"MAC": "00:1B:63:00:00:01", "SSID": "Example", "rssi": -50},
            },
            ("00:1B:63:00:00:01", "Example", -50, "WIFI", "wifi"),
            id="fields",
        ),
        pytest.param(
            {"type": "DATA:AP", "data": "Example,00:1B:63:00:00:01,6,-50,[WPA2]"},
            ("00:1B:63:00:00:01", "Example", -50, "WIFI", "wifi"),
            id="a_line",
        ),
        pytest.param(
            {"type": "DATA:AP", "data": 'Example,"00:1B'},
            (None, None, None, "UNKNOWN", None),
            id="a_line_that_cannot_be_read",
        ),
        pytest.param(
            {
                "type": "DATA:AP",
                "MAC": "00:1B:63:00:00:02",
                "data": {"MAC": "00:1B:63:00:00:01", "SSID": "Example"},
            },
            ("00:1B:63:00:00:02", None, None, "UNKNOWN", None),
            id="its_own_address",
        ),
    ],
)
def test_a_record_inside_an_event_is_read_and_kept_as_it_was_sent(row, found):
    record = normalise_record(row, "u" * 32, 1)
    names = ("mac", "ssid", "rssi", "radio_type", "source_collection")
    assert tuple(record[name] for name in names) == found
    assert json.loads(record["raw_json"]) == row
