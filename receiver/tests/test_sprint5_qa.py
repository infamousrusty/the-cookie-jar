"""Sprint 5 QA regression tests for parser, classification and ingestion boundaries."""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from wardrive_receiver.classification import classify, load_rules
from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.parser import (
    PayloadError,
    detect_format,
    extract_records,
    parse_payload,
)


def test_parser_rejects_empty_and_invalid_text_payloads() -> None:
    with pytest.raises(PayloadError, match="empty_payload"):
        detect_format(b" \n\t", "text/plain")
    with pytest.raises(PayloadError, match="invalid_text_encoding"):
        detect_format(b"\xff\xfe", "application/octet-stream")
    with pytest.raises(PayloadError, match="unable_to_detect_payload_format"):
        detect_format(b"not a recognised capture", "text/plain")


def test_parser_rejects_unsupported_media_type_and_multipart() -> None:
    with pytest.raises(PayloadError, match="unsupported_content_type"):
        detect_format(b"\xff\xfe", "application/pdf")
    with pytest.raises(PayloadError, match="multipart_not_supported"):
        detect_format(b"--boundary", "multipart/form-data")


def test_parser_rejects_duplicate_csv_headers_and_malformed_stream() -> None:
    with pytest.raises(PayloadError, match="csv_duplicate_headers"):
        parse_payload(b"MAC,mac,SSID\nAA:BB:CC:DD:EE:FF,AA:BB:CC:DD:EE:FF,test\n", "text/csv")
    with pytest.raises(PayloadError, match="unsupported_biscuit_frame"):
        parse_payload(b"DATA:UNKNOWN:a,b,c\n", "text/plain")


def test_parser_preserves_bom_and_extra_csv_columns() -> None:
    payload = b"\xef\xbb\xbfMAC,SSID,Type\nAA:BB:CC:DD:EE:FF,LabNet,WIFI,extra-a,extra-b\n"
    fmt, count = parse_payload(payload, "application/octet-stream")
    assert (fmt, count) == ("csv", 1)
    record = extract_records(payload, fmt)[0]
    assert record["SSID"] == "LabNet"
    assert record["_extra_columns"] == ["extra-a", "extra-b"]


def test_classifier_prefers_explicit_category_over_custom_rules() -> None:
    result = classify(
        {"Name": "flock sensor"},
        "BLE",
        "FLOCK",
        [
            {
                "id": "custom.rule",
                "category": "OVERRIDE",
                "match": [{"field": "Name", "operator": "present"}],
            }
        ],
    )
    assert result.category == "FLOCK"
    assert result.rule_id == "builtin.signature-taxonomy"
    assert result.confidence == 0.96


def test_classifier_supports_all_rule_operators_and_confidence_bounds(tmp_path) -> None:
    rule_file = tmp_path / "rules.json"
    rule_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "rules": [
                    {"id": "invalid.no-match-array", "category": "BAD", "match": []},
                    {
                        "id": "invalid.unknown-operator",
                        "category": "BAD",
                        "match": [{"field": "Name", "operator": "regex", "value": "x"}],
                    },
                    {
                        "id": "custom.prefix-and-equals",
                        "technology": "BLE",
                        "category": "CUSTOM",
                        "confidence": 4.2,
                        "match": [
                            {"field": "Name", "operator": "prefix", "value": "watch"},
                            {"field": "Type", "operator": "equals", "value": "BLE"},
                            {"field": "Payload", "operator": "present"},
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    rules = load_rules(rule_file)
    assert len(rules) == 1
    result = classify(
        {"Name": "WatchTag", "Type": "ble", "Payload": "010203"},
        "BLE",
        "UNCLASSIFIED",
        rules,
    )
    assert result.category == "CUSTOM"
    assert result.confidence == 1.0
    assert result.rule_id == "custom.prefix-and-equals"
    assert result.evidence == ("Name:prefix", "Type:equals", "Payload:present")


def test_classifier_falls_back_conservatively_for_unknown_technology() -> None:
    result = classify({"Name": "unknown"}, "UNKNOWN", "UNCLASSIFIED", [])
    assert result.category == "UNCLASSIFIED"
    assert result.confidence == 0.0
    assert result.rule_id == "builtin.no-match"


def test_database_connection_context_closes_on_success_and_exception(tmp_path) -> None:
    db = WardriveDatabase(tmp_path / "connection-lifecycle.sqlite")
    db.initialize_sync()

    with db._connect() as connection:
        connection.execute("INSERT INTO meta(key, value) VALUES('qa-success', '1')")
        successful_connection = connection

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        successful_connection.execute("SELECT 1")

    with pytest.raises(RuntimeError, match="force rollback"), db._connect() as connection:
        connection.execute("INSERT INTO meta(key, value) VALUES('qa-rollback', '1')")
        failed_connection = connection
        raise RuntimeError("force rollback")

    with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        failed_connection.execute("SELECT 1")

    with db._connect() as connection:
        assert (
            connection.execute("SELECT value FROM meta WHERE key='qa-success'").fetchone()[0] == "1"
        )
        assert connection.execute("SELECT 1 FROM meta WHERE key='qa-rollback'").fetchone() is None


def test_parser_to_sqlite_ingestion_round_trip_and_integrity(tmp_path) -> None:
    payload = (
        b'{"observations":['
        b'{"Type":"WIFI","MAC":"AA:BB:CC:DD:EE:FF","SSID":"Sprint5-Lab","RSSI":-61},'
        b'{"Type":"BLE","MAC":"11:22:33:44:55:66","Name":"QA-Beacon","RSSI":-75}'
        b"]}"
    )
    payload_format, count = parse_payload(payload, "application/json")
    assert payload_format == "json" and count == 2

    db = WardriveDatabase(tmp_path / "end-to-end.sqlite")
    db.initialize_sync()
    upload_id = "f" * 32
    metadata = {
        "submission_id": upload_id,
        "received_at": "2026-10-30T08:00:00+00:00",
        "format": payload_format,
        "content_type": "application/json",
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
        "payload_bytes": len(payload),
        "record_count": count,
    }
    assert db.ingest_upload_sync(payload, metadata, f"incoming/2026-10-30/{upload_id}") == 2
    assert db.list_observations_sync(query="Sprint5-Lab")["total"] == 1
    assert db.list_observations_sync(radio_type="BLE")["total"] == 1
    assert db.get_upload_sync(upload_id)["integrity_status"] == "verified"
    assert db.integrity_check_sync()["ok"] is True
