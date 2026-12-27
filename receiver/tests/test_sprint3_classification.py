"""Sprint 3 tests: explainable classification, offline enrichment, cellular fields and profiles."""

from __future__ import annotations

import json
from pathlib import Path

from wardrive_receiver.database import WardriveDatabase, normalise_record
from wardrive_receiver.enrichment import OfflineRegistry


def test_wifi_classification_and_ieee_vendor_lookup():
    row = {
        "Type": "WIFI",
        "MAC": "64:fa:2b:00:00:01",
        "SSID": "sample-ap",
        "FirstSeen": "2026-10-12 00:06:19",
        "RSSI": "-91",
    }
    canonical = normalise_record(row, "a" * 32, 1)
    assert canonical["technology"] == "WIFI"
    assert canonical["detection_category"] == "WIFI_ACCESS_POINT"
    assert canonical["classification_confidence"] > 0
    assert canonical["classification_rule_id"] == "builtin.wifi-transport"
    assert canonical["vendor_name"] == "Sagemcom Broadband SAS"
    assert canonical["vendor_prefix"] == "64FA2B"
    assert canonical["vendor_registry"] == "IEEE MA-L"
    second = normalise_record({"Type": "WIFI", "MAC": "a4:22:49:00:00:02"}, "a" * 32, 2)
    assert second["vendor_name"] == "Sagemcom Broadband SAS"


def test_randomised_or_multicast_addresses_are_not_given_false_vendor():
    registry = OfflineRegistry.load()
    # The locally administered bit is set; OUI attribution is not reliable.
    assert registry.lookup_vendor("02:FA:2B:00:00:01")["vendor_name"] is None
    # The multicast bit is set.
    assert registry.lookup_vendor("01:FA:2B:00:00:01")["vendor_name"] is None


def test_bluetooth_company_and_service_uuid_enrichment():
    row = {
        "Type": "BT",
        "MAC": "AA:BB:CC:00:00:03",
        "companyId": "0x004C",
        "serviceUUIDs": ["180F", "0000180a-0000-1000-8000-00805f9b34fb"],
    }
    canonical = normalise_record(row, "b" * 32, 1)
    assert canonical["bluetooth_company_id"] == "004C"
    assert canonical["bluetooth_company_name"] == "Apple Inc."
    names = json.loads(canonical["service_uuid_names"])
    assert names[0]["name"] == "Battery Service"
    assert names[1]["name"] == "Device Information"


def test_cellular_fields_are_preserved_as_strings_and_numeric_metrics():
    row = {
        "Type": "CELLULAR",
        "MCC": "234",
        "MNC": "015",
        "TAC": "01023",
        "CellID": "123456789012",
        "eNodeB": "12345",
        "PCI": "321",
        "Band": "B20",
        "RAT": "LTE",
        "RSRP": "-103.5",
        "RSRQ": "-12",
        "SINR": "8.5",
        "RSSI": "-88",
    }
    canonical = normalise_record(row, "c" * 32, 1)
    assert canonical["technology"] == "CELLULAR"
    assert canonical["detection_category"] == "CELLULAR_CELL"
    assert canonical["mcc"] == "234"
    assert canonical["mnc"] == "015"
    assert canonical["tac"] == "01023"
    assert canonical["cell_id"] == "123456789012"
    assert canonical["pci"] == 321
    assert canonical["rsrp"] == -103.5
    assert canonical["rsrq"] == -12.0
    assert canonical["sinr"] == 8.5


def test_custom_rule_loader_classifies_and_reports_rule_id(tmp_path: Path):
    from wardrive_receiver.classification import classify, load_rules, normalise_rules

    rule_path = tmp_path / "classification_rules.json"
    rule_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "rules": [
                    {
                        "id": "custom.watch-beacon",
                        "technology": "BLUETOOTH",
                        "category": "CUSTOM_BEACON",
                        "confidence": 0.83,
                        "match": [{"field": "Name", "operator": "contains", "value": "watch"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rules = load_rules(rule_path)
    for text in ("9" * 5000, "[" * 100_000):
        rule_path.write_text(text, encoding="utf-8")
        assert load_rules(rule_path) == []
    result = classify({"Name": "field-watch"}, "BLUETOOTH", "UNCLASSIFIED", rules)
    assert result.category == "CUSTOM_BEACON"
    # A category is stored in the form in which a filter can ask for it.
    for written, stored in (
        ("My beacon, v2", "MY_BEACON__V2"),
        ("  \u76d1 ", "UNCLASSIFIED"),
        ("Überwachung", "UBERWACHUNG"),
    ):
        named = normalise_rules({"schema_version": 1, "rules": [{**rules[0], "category": written}]})
        assert named[0]["category"] == stored
        found = classify({"Name": "field-watch"}, "BLUETOOTH", "UNCLASSIFIED", named)
        assert found.category == stored
    assert result.confidence == 0.83
    assert result.rule_id == "custom.watch-beacon"


def test_profiles_sessions_and_enrichment_backfill_preserve_annotations(tmp_path: Path):
    db = WardriveDatabase(tmp_path / "profiles.sqlite")
    db.initialize_sync()
    upload_id = "d" * 32
    payload = json.dumps(
        {
            "observations": [
                {
                    "type": "WIFI",
                    "mac": "64:fa:2b:00:00:01",
                    "ssid": "one",
                    "timestamp": "2026-10-12T10:00:00Z",
                    "rssi": -70,
                    "latitude": 54.5,
                    "longitude": -1.1,
                },
                {
                    "type": "WIFI",
                    "mac": "64:fa:2b:00:00:01",
                    "ssid": "one",
                    "timestamp": "2026-10-12T10:05:00Z",
                    "rssi": -60,
                    "latitude": 54.5,
                    "longitude": -1.1,
                },
            ]
        }
    ).encode()
    import hashlib

    db.ingest_upload_sync(
        payload,
        {
            "submission_id": upload_id,
            "format": "json",
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "received_at": "2026-10-12T10:10:00Z",
        },
        "incoming/sample",
    )
    rows = db.list_observations_sync(page=1, page_size=10)["items"]
    assert len(rows) == 2
    assert rows[0]["technology"] == "WIFI"
    assert rows[0]["detection_category"] == "WIFI_ACCESS_POINT"
    assert rows[0]["classification_rule_id"] == "wifi-ap-ssid"
    assert rows[0]["classification_confidence"] == 0.72
    db.update_observation_sync(
        rows[0]["id"], note="preserve this", review_status="interesting", map_excluded=True
    )
    # Simulate the v7 database layout: remove only Sprint 3 columns, leaving
    # source records and analyst annotations untouched, then run the real v8 upgrade.
    sprint3_columns = (
        "technology",
        "classification_confidence",
        "classification_rule_id",
        "classification_evidence",
        "vendor_name",
        "vendor_prefix",
        "vendor_registry",
        "address_flags",
        "bluetooth_company_id",
        "bluetooth_company_name",
        "service_uuid_names",
        "mcc",
        "mnc",
        "lac",
        "tac",
        "cell_id",
        "enodeb_id",
        "nci",
        "pci",
        "band",
        "network_generation",
        "rsrp",
        "rsrq",
        "sinr",
    )
    with db._connect() as connection:
        connection.execute("DROP INDEX IF EXISTS idx_obs_device")
        connection.execute("DROP INDEX IF EXISTS idx_obs_address")
        connection.execute("DROP INDEX IF EXISTS idx_obs_opted_out")
        connection.execute("DROP INDEX IF EXISTS idx_obs_vendor")
        connection.execute("DROP INDEX IF EXISTS idx_obs_cell")
        for column in sprint3_columns:
            connection.execute(f"ALTER TABLE observations DROP COLUMN {column}")
        connection.execute("UPDATE meta SET value='7' WHERE key='schema_version'")
    db.initialize_sync()
    result = db.backfill_sprint3_batch_sync(1)
    assert result["updated"] == 1 and not result["done"]
    result = db.backfill_sprint3_batch_sync(10)
    assert result["updated"] == 1 and result["done"]
    profile_list = db.device_profiles_sync(page=1, page_size=20)
    assert profile_list["total"] == 1
    profile = db.device_profile_sync("64:fa:2b:00:00:01", "WIFI")
    assert profile is not None
    assert profile["summary"]["observations"] == 2
    assert profile["summary"]["sessions"] == 1
    assert profile["summary"]["vendor_name"] == "Sagemcom Broadband SAS"
    assert profile["summary"]["rssi_trend"] == 10.0
    record = db.get_observation_sync(rows[0]["id"])
    assert record["note"] == "preserve this"
    assert record["review_status"] == "interesting"
    assert record["map_excluded"] == 1
    assert db.map_sessions_sync()["total"] == 1
    on_map = db.map_summary_sync(since="2026-10-12", until="2026-10-12")
    assert on_map["total"] == 1  # one record is intentionally map-excluded
