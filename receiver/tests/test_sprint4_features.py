"""Sprint 4 tests: HA detection event payloads, saved searches and exports."""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import xml.etree.ElementTree as ET

from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.events import build_device_event_payload
from wardrive_receiver.exports import serialise_export
from wardrive_receiver.saved_searches import normalise_saved_filters

CSV_SAMPLE = (
    b"WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
    b"MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
    b"AA:BB:CC:DD:EE:FF,test-network,WIFI,2026-10-12 00:01:00,54.5,-1.1,-58,8\n"
    b"10:20:30:40:50:60,unnamed,BLE,2026-10-12 00:01:01,54.51,-1.11,-83,9\n"
)


def _meta(upload_id: str, payload: bytes) -> dict:
    return {
        "submission_id": upload_id,
        "received_at": "2026-10-12T00:02:00+00:00",
        "format": "csv",
        "content_type": "text/csv",
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "payload_bytes": len(payload),
        "record_count": 2,
    }


def test_database_returns_only_first_seen_unique_devices(tmp_path):
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    first = _meta("a" * 32, CSV_SAMPLE)
    count, devices = db.ingest_upload_sync(
        CSV_SAMPLE,
        first,
        "incoming/2026-10-12/" + first["submission_id"],
        include_new_devices=True,
    )
    assert count == 2
    assert len(devices) == 2
    assert {item["mac"] for item in devices} == {"AA:BB:CC:DD:EE:FF", "10:20:30:40:50:60"}

    later_payload = (
        b"WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
        b"MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
        b"AA:BB:CC:DD:EE:FF,test-network,WIFI,2026-10-12 01:01:00,54.5,-1.1,-61,8\n"
        b"20:30:40:50:60:70,new-network,WIFI,2026-10-12 01:01:01,54.52,-1.12,-70,9\n"
    )
    second = _meta("b" * 32, later_payload)
    count2, new_devices = db.ingest_upload_sync(
        later_payload,
        second,
        "incoming/2026-10-12/" + second["submission_id"],
        include_new_devices=True,
    )
    assert count2 == 2
    assert len(new_devices) == 1
    assert new_devices[0]["mac"] == "20:30:40:50:60:70"


def test_event_payload_is_pseudonymous_by_default_and_identifier_opt_in():
    record = {
        "mac": "AA:BB:CC:DD:EE:FF",
        "ssid": "private-network",
        "latitude": 54.5,
        "longitude": -1.1,
        "raw_json": "{secret payload}",
        "technology": "WIFI",
        "radio_type": "WIFI",
        "detection_category": "WIFI_ACCESS_POINT",
        "vendor_name": "Example Vendor",
        "timestamp": "2026-10-12T00:01:00+00:00",
        "rssi": -58,
    }
    secret = b"install-secret-a"
    event = build_device_event_payload(
        record, device_key_secret=secret, source_id="source-123", source_name="Pager"
    )
    assert event["action"] == "device_detected"
    # S4: device_key is an HMAC under a per-install secret, not a plain digest,
    # so it is not reversible by brute-forcing the small MAC space.
    assert (
        event["device_key"]
        == hmac.new(secret, b"WIFI:aa:bb:cc:dd:ee:ff", hashlib.sha256).hexdigest()[:20]
    )
    assert event["device_key"] != hashlib.sha256(b"WIFI:aa:bb:cc:dd:ee:ff").hexdigest()[:20]
    # A different install secret yields a different key for the same device.
    other = build_device_event_payload(record, device_key_secret=b"install-secret-b")
    assert other["device_key"] != event["device_key"]
    assert "mac" not in event
    assert "ssid" not in event and "latitude" not in event and "raw_json" not in event
    identified = build_device_event_payload(
        record, device_key_secret=secret, include_identifiers=True
    )
    assert identified["mac"] == record["mac"]


def test_saved_search_filters_are_bounded_and_validated():
    filters = normalise_saved_filters(
        {
            "query": "  test " + ("x" * 150),
            "radio_type": "WIFI",
            "since": "2026-10-13",
            "until": "2026-10-12",
            "review_status": "root",
            "min_rssi": "-250",
            "max_rssi": "-40",
            "unexpected": "discard-me",
        }
    )
    assert len(filters["query"]) == 100
    assert filters["radio_type"] == "WIFI"
    assert "since" not in filters and "until" not in filters
    assert "review_status" not in filters
    assert "min_rssi" not in filters
    assert filters["max_rssi"] == -40
    assert "unexpected" not in filters
    assert normalise_saved_filters({"min_rssi": -30, "max_rssi": -70}) == {}
    assert normalise_saved_filters({"min_rssi": True}) == {}


def test_csv_export_neutralises_formula_injection_and_uses_csv_mime():
    rows = [{"id": 1, "ssid": '=HYPERLINK("https://evil.invalid")', "mac": "AA:BB:CC:DD:EE:FF"}]
    body, mime, extension = serialise_export(rows, "csv")
    assert mime == "text/csv"
    assert extension == "csv"
    decoded = body.decode("utf-8-sig")
    parsed = list(csv.DictReader(io.StringIO(decoded)))
    assert parsed[0]["ssid"].startswith("'=")


def test_json_export_is_valid_and_has_only_allowlisted_fields():
    body, mime, extension = serialise_export(
        [{"id": 1, "mac": "AA:BB:CC:DD:EE:FF", "latitude": 54.5, "private_token": "no"}],
        "json",
    )
    assert mime == "application/json"
    assert extension == "json"
    rows = json.loads(body)
    assert rows == [{"id": 1, "mac": "AA:BB:CC:DD:EE:FF", "latitude": 54.5}]


def test_kml_export_escapes_text_and_skips_invalid_coordinates():
    rows = [
        {
            "id": 1,
            "ssid": "<private & network>",
            "latitude": 54.5,
            "longitude": -1.1,
            "altitude": "bad",
        },
        {"id": 2, "ssid": "invalid", "latitude": 999, "longitude": 0},
    ]
    body, mime, extension = serialise_export(rows, "kml")
    assert mime == "application/vnd.google-earth.kml+xml"
    assert extension == "kml"
    root = ET.fromstring(body)
    ns = {"k": "http://www.opengis.net/kml/2.2"}
    placemarks = root.findall(".//k:Placemark", ns)
    assert len(placemarks) == 1
    assert placemarks[0].find("k:name", ns).text == "<private & network>"
    assert placemarks[0].find(".//k:coordinates", ns).text == "-1.10000000,54.50000000,0.00"


def test_csv_formula_guard_also_handles_malformed_numeric_fields():
    body, _, _ = serialise_export([{"rssi": '=WEBSERVICE(\\"https://bad.invalid\\")'}], "csv")
    parsed = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
    assert parsed[0]["rssi"].startswith("'=")


def test_export_privacy_transform_is_applied_before_serialisation():
    from wardrive_receiver.security import apply_export_privacy

    source = [
        {
            "id": 1,
            "mac": "AA:BB:CC:DD:EE:FF",
            "latitude": 54.54321,
            "longitude": -1.12345,
            "ssid": "open-network",
        }
    ]
    filtered = apply_export_privacy(source, redact_macs=True, coordinate_precision=2)
    body, _, _ = serialise_export(filtered, "json")
    exported = json.loads(body)[0]
    assert exported["mac"] != "AA:BB:CC:DD:EE:FF"
    assert exported["latitude"] == 54.54
    assert exported["longitude"] == -1.12


def test_csv_formula_guard_handles_leading_whitespace_controls():
    body, _, _ = serialise_export([{"ssid": "\t=SUM(1,1)"}], "csv")
    parsed = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
    assert parsed[0]["ssid"].startswith("'")
