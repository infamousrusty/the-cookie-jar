"""Device-profile date and detection-category filter regression tests."""

from __future__ import annotations

import hashlib
import json

from wardrive_receiver.database import WardriveDatabase


def _ingest(
    db: WardriveDatabase, rows: list[dict], upload_id: str = "e" * 32, **about: object
) -> None:
    payload = json.dumps({**about, "observations": rows}).encode()
    db.ingest_upload_sync(
        payload,
        {
            "submission_id": upload_id,
            "format": "json",
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "received_at": "2026-10-30T12:00:00Z",
        },
        "incoming/device-profile-filter-test",
    )


def test_a_device_with_very_many_categories_does_not_fill_the_list(tmp_path):
    db = WardriveDatabase(tmp_path / "device-filters.sqlite")
    db.initialize_sync()
    record = {"mac": "12:20:30:40:50:60", "classification_confidence": 1}
    record |= {"radio_type": "BLE", "classification_rule_id": "own"}
    records = [{**record, "detection_category": f"KIND_{number}"} for number in range(500)]
    about = {"format": "cookie-jar-observations", "version": 2, "profile": "evidence"}
    _ingest(db, records, **about)
    (device,) = db.device_profiles_sync()["items"]
    assert device["observations"] == 500
    assert len(device["detection_categories"].split(",")) == 20


def test_device_profiles_filter_by_detection_category_and_combined_date(tmp_path):
    db = WardriveDatabase(tmp_path / "device-filters.sqlite")
    db.initialize_sync()
    _ingest(
        db,
        [
            {
                "Type": "FLOCK",
                "MAC": "10:20:30:40:50:60",
                "Name": "Flock Camera",
                "RSSI": "-60",
                "FirstSeen": "2026-10-01T10:00:00Z",
            },
            {
                "Type": "WIFI",
                "MAC": "20:30:40:50:60:70",
                "detectionCategory": "BISCUIT",
                "RSSI": "-65",
                "FirstSeen": "2026-10-02T10:00:00Z",
            },
            {
                "Type": "WIFI",
                "MAC": "15:25:35:45:55:65",
                "detectionCategory": "FLOCK_SIGNATURE",
                "RSSI": "-62",
                "FirstSeen": "2026-10-02T11:00:00Z",
            },
            {
                "Type": "BLE",
                "MAC": "30:40:50:60:70:80",
                "detectionCategory": "AIRTAG",
                "RSSI": "-70",
                "FirstSeen": "2026-10-03T10:00:00Z",
            },
            {
                "Type": "WIFI",
                "MAC": "40:50:60:70:80:90",
                "SSID": "ordinary-ap",
                "RSSI": "-75",
                "FirstSeen": "2026-10-04T10:00:00Z",
            },
        ],
    )
    all_profiles = db.device_profiles_sync(page=1, page_size=20)
    assert all_profiles["total"] == 5

    flock = db.device_profiles_sync(page=1, page_size=20, detection_category="FLOCK")
    assert flock["total"] == 1
    assert flock["items"][0]["detection_categories"] == "FLOCK"
    assert flock["items"][0]["mac"] == "10:20:30:40:50:60"

    flock_family = db.device_profiles_sync(
        page=1,
        page_size=20,
        detection_category="FLOCK_FAMILY",
    )
    assert flock_family["total"] == 2
    assert {item["detection_categories"] for item in flock_family["items"]} == {
        "FLOCK",
        "FLOCK_SIGNATURE",
    }

    biscuit = db.device_profiles_sync(page=1, page_size=20, detection_category="BISCUIT")
    assert biscuit["total"] == 1
    assert biscuit["items"][0]["detection_categories"] == "BISCUIT"

    airtag_in_date_window = db.device_profiles_sync(
        page=1,
        page_size=20,
        detection_category="AIRTAG",
        since="2026-10-03",
        until="2026-10-03",
    )
    assert airtag_in_date_window["total"] == 1
    assert airtag_in_date_window["items"][0]["detection_categories"] == "AIRTAG"

    no_match = db.device_profiles_sync(
        page=1,
        page_size=20,
        detection_category="FLOCK",
        since="2026-10-02",
        until="2026-10-04",
    )
    assert no_match["total"] == 0


def test_device_profiles_all_categories_expose_categories_for_each_profile(tmp_path):
    db = WardriveDatabase(tmp_path / "device-multicategory.sqlite")
    db.initialize_sync()
    _ingest(
        db,
        [
            {
                "Type": "WIFI",
                "MAC": "50:60:70:80:90:A0",
                "detectionCategory": "BISCUIT",
                "FirstSeen": "2026-10-01T10:00:00Z",
            },
            {
                "Type": "WIFI",
                "MAC": "50:60:70:80:90:A0",
                "SSID": "same-device",
                "FirstSeen": "2026-10-02T10:00:00Z",
            },
        ],
        upload_id="f" * 32,
    )
    profiles = db.device_profiles_sync(page=1, page_size=20)
    assert profiles["total"] == 1
    assert set(profiles["items"][0]["detection_categories"].split(",")) == {
        "BISCUIT",
        "WIFI_ACCESS_POINT",
    }
