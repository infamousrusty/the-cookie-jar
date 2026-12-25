"""Tests for the finding-patches applied during the receiver port.

Covers review findings S1 (parser resource bounds), S4 (keyed device
pseudonyms) and S9 (share-safe export profile), plus the core credential
registry the ingest boundary depends on.
"""

from __future__ import annotations

import json

import pytest

from wardrive_receiver.events import build_device_event_payload, derive_device_key
from wardrive_receiver.exports import EXPORT_FIELDS
from wardrive_receiver.parser import (
    DEFAULT_LIMITS,
    ParserLimits,
    PayloadError,
    extract_records,
    parse_payload,
)
from wardrive_receiver.security import (
    REDACTED,
    SourceTokenRegistry,
    apply_export_privacy,
    generate_token,
    share_safe_export_privacy,
    token_digest,
    valid_token,
)

# --- S1: parser resource bounds -------------------------------------------


def test_s1_record_cap_rejects_oversized_record_count():
    line = b"DATA:AP:W,aa:bb:cc:dd:ee:ff,6,-50,[WPA2]\n"
    with pytest.raises(PayloadError, match="too_many_records"):
        extract_records(line * 10, "biscuit_stream", ParserLimits(max_records=3))


def test_s1_json_nesting_depth_is_bounded_before_load():
    deep = ("[" * 200) + "0" + ("]" * 200)
    with pytest.raises(PayloadError, match="json_nesting_too_deep"):
        extract_records(deep.encode(), "json", ParserLimits(max_json_depth=64))


def test_s1_long_stream_line_is_rejected():
    payload = b"DATA:AP:" + b"X" * 100 + b",aa:bb:cc:dd:ee:ff,6,-50,[WPA2]"
    with pytest.raises(PayloadError, match="stream_line_too_long"):
        extract_records(payload, "biscuit_stream", ParserLimits(max_line_bytes=16))


def test_s1_valid_payloads_unaffected_by_default_limits():
    stream = b"DATA:AP:MyWifi,aa:bb:cc:dd:ee:ff,6,-50,[WPA2]"
    assert parse_payload(stream, "text/plain") == ("biscuit_stream", 1)
    doc = json.dumps({"observations": [{"mac": "aa:bb:cc:dd:ee:ff"}]}).encode()
    assert parse_payload(doc, "application/json", DEFAULT_LIMITS) == ("json", 1)


# --- S4: keyed device pseudonyms ------------------------------------------


def test_s4_device_key_requires_a_secret():
    with pytest.raises(ValueError, match="non-empty"):
        derive_device_key(b"", "WIFI", "aa:bb:cc:dd:ee:ff")


def test_s4_device_key_is_install_scoped_and_stable():
    a1 = derive_device_key(b"secret-a", "WIFI", "AA:BB:CC:DD:EE:FF")
    a2 = derive_device_key(b"secret-a", "WIFI", "aa:bb:cc:dd:ee:ff")
    b1 = derive_device_key(b"secret-b", "WIFI", "aa:bb:cc:dd:ee:ff")
    assert a1 == a2  # stable within an install, case-insensitive on MAC
    assert a1 != b1  # opaque across installs
    assert len(a1) == 20


def test_s4_event_payload_excludes_identifiers_by_default():
    record = {"mac": "AA:BB:CC:DD:EE:FF", "ssid": "home", "technology": "WIFI"}
    event = build_device_event_payload(record, device_key_secret=b"secret")
    assert "mac" not in event and "ssid" not in event


# --- S9: share-safe export profile ----------------------------------------


def test_s9_share_safe_redacts_and_coarsens():
    rows = [
        {
            "mac": "aa:bb:cc:dd:ee:ff",
            "node_mac": "11:22:33:44:55:66",
            "ssid": "The Smith Family",
            "note": "seen outside number 12",
            "latitude": 54.123456,
            "longitude": -1.234567,
        }
    ]
    out = share_safe_export_privacy(rows)[0]
    assert out["mac"] == REDACTED and out["node_mac"] == REDACTED
    assert out["ssid"] == REDACTED
    assert out["note"] is None
    assert out["latitude"] == 54.12 and out["longitude"] == -1.23
    # Evidence copy is untouched.
    assert rows[0]["ssid"] == "The Smith Family"


def test_s9_share_safe_leaves_no_way_back_to_the_place():
    cell = {
        "lac": 1234,
        "tac": "2345",
        "cell_id": 87654321,
        "enodeb_id": 342399,
        "nci": "1",
        "pci": 0,
    }
    kept = {"technology": "LTE", "mcc": 1, "mnc": 1, "band": 20, "rsrp": -101, "vendor_name": "V"}
    row = {
        **cell,
        **kept,
        "vendor_prefix": "AABBCC",
        "altitude": 81.4,
        "latitude": 1.234,
        "longitude": 2.0,
    }
    assert set(row) <= set(EXPORT_FIELDS)  # these are the names the file uses
    out = share_safe_export_privacy([row])[0]
    assert {out[field] for field in cell} == {REDACTED}
    assert out["vendor_prefix"] == REDACTED and out["altitude"] is None
    assert {field: out[field] for field in kept} == kept
    # Nothing is invented for a row that is not a mobile one.
    bare = share_safe_export_privacy([{"mac": "", "cell_id": None, "nci": ""}])[0]
    assert bare == {"mac": "", "cell_id": None, "nci": ""}
    assert row["cell_id"] == 87654321  # the evidence copy is untouched


def test_s9_granular_flags_are_independent():
    rows = [{"mac": "aa:bb:cc:dd:ee:ff", "ssid": "x", "note": "n", "cell_id": 7}]
    only_ssid = apply_export_privacy(rows, suppress_ssids=True)[0]
    assert only_ssid["ssid"] == REDACTED
    assert only_ssid["mac"] == "aa:bb:cc:dd:ee:ff"  # not redacted
    assert only_ssid["note"] == "n"  # not dropped
    assert only_ssid["cell_id"] == 7
    only_macs = apply_export_privacy(rows, redact_macs=True)[0]
    assert (only_macs["mac"], only_macs["cell_id"]) == (REDACTED, 7)
    only_cells = apply_export_privacy(rows, redact_cells=True)[0]
    assert (only_cells["mac"], only_cells["cell_id"]) == ("aa:bb:cc:dd:ee:ff", REDACTED)


def test_s9_rejects_invalid_coordinate_precision():
    with pytest.raises(ValueError, match="invalid_coordinate_precision"):
        apply_export_privacy([], coordinate_precision=9)


# --- Core credential registry (ingest trust boundary) ---------------------


def test_registry_persists_only_digests_and_authenticates():
    token = generate_token()
    registry = SourceTokenRegistry()
    source_id = registry.add_source("Node North", token, quota_per_hour=60)
    serialised = json.dumps(registry.as_store_data())
    assert token not in serialised
    assert token_digest(token) in serialised
    assert registry.authenticate(token)["source_id"] == source_id
    assert registry.authenticate(generate_token()) is None
    assert "token_hash" not in registry.list_sources()[0]


def test_registry_rejects_duplicate_tokens_and_short_tokens():
    token = generate_token()
    registry = SourceTokenRegistry()
    registry.add_source("A", token)
    with pytest.raises(ValueError, match="duplicate_token"):
        registry.add_source("B", token)
    assert not valid_token("short")
