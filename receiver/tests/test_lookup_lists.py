"""Regression tests for safe administrator-managed enrichment lists."""

from __future__ import annotations

import pytest

from wardrive_receiver.classification import classify
from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.lookup_lists import (
    load_persisted_lists,
    normalise_lookup_payload,
    normalise_lookup_url,
)


def test_lookup_url_allows_only_direct_https_github_raw_content() -> None:
    assert normalise_lookup_url(
        "https://raw.githubusercontent.com/example/registry/0123456789abcdef/list.json"
    ).startswith("https://raw.githubusercontent.com/")
    assert (
        normalise_lookup_url("https://github.com/jow-/oui-database/raw/refs/heads/master/oui.json")
        == "https://raw.githubusercontent.com/jow-/oui-database/master/oui.json"
    )
    for value in (
        "http://raw.githubusercontent.com/example/list.json",
        "https://github.com/example/repository/blob/main/list.json",
        "https://github.com/example/repository/raw/",
        "https://127.0.0.1/list.json",
        "https://raw.githubusercontent.com@example.invalid/list.json",
    ):
        with pytest.raises(ValueError, match="invalid_lookup_url"):
            normalise_lookup_url(value)


def test_lookup_payload_is_schema_bound_and_rejects_unknown_structure() -> None:
    payload = {
        "schema_version": 1,
        "kind": "ieee_oui",
        "items": [{"prefix": "00:11:22", "bits": 24, "vendor": "Example Vendor"}],
    }
    assert normalise_lookup_payload("ieee_oui", payload) == [
        {
            "prefix": "001122",
            "bits": "24",
            "vendor": "Example Vendor",
            "registry": "Custom lookup",
            "updated_at": "",
        }
    ]
    with pytest.raises(ValueError, match="invalid_lookup_payload"):
        normalise_lookup_payload("ieee_oui", {"schema_version": 1, "kind": "ieee_oui", "items": []})


def test_cached_lookup_data_enriches_new_observations_and_rules(tmp_path) -> None:
    lookups = [
        {
            "id": "a" * 32,
            "kind": "ieee_oui",
            "enabled": True,
            "entries": [
                {
                    "prefix": "001122",
                    "bits": "24",
                    "vendor": "Remote Vendor",
                    "registry": "Test",
                    "updated_at": "",
                }
            ],
        },
        {
            "id": "b" * 32,
            "kind": "classification_rules",
            "enabled": True,
            "entries": [
                {
                    "id": "remote.test",
                    "technology": "WIFI",
                    "category": "REMOTE_TEST",
                    "confidence": 0.9,
                    "match": [{"field": "SSID", "operator": "equals", "value": "remote"}],
                }
            ],
        },
    ]
    db = WardriveDatabase(tmp_path / "lookup.sqlite", lookup_lists=lookups)
    assert db.registry.lookup_vendor("00:11:22:33:44:55")["vendor_name"] == "Remote Vendor"
    assert classify({"SSID": "remote"}, "WIFI", "UNCLASSIFIED", db.rules).rule_id == "remote.test"


def test_invalid_persisted_lookup_is_skipped() -> None:
    assert (
        load_persisted_lists({"items": [{"id": "not-an-id", "url": "https://localhost/list.json"}]})
        == []
    )


def test_jow_oui_database_flat_triples_are_supported_and_match_prefixes(tmp_path) -> None:
    payload = [
        "0",
        24,
        "Special zero-address note",
        "1122000000",
        24,
        "Example Vendor",
        "102233400000",
        28,
        "More Specific Vendor",
    ]
    entries = normalise_lookup_payload("ieee_oui", payload)
    assert len(entries) == 2
    assert entries[0]["prefix"] == "001122000000"
    assert entries[1]["prefix"] == "102233400000"
    db = WardriveDatabase(
        tmp_path / "jow.sqlite",
        lookup_lists=[
            {
                "id": "c" * 32,
                "kind": "ieee_oui",
                "enabled": True,
                "entries": entries,
            }
        ],
    )
    assert db.registry.lookup_vendor("00:11:22:AA:BB:CC")["vendor_name"] == "Example Vendor"
    assert db.registry.lookup_vendor("10:22:33:4A:BB:CC")["vendor_name"] == "More Specific Vendor"


def test_jow_oui_database_rejects_malformed_flat_triples() -> None:
    with pytest.raises(ValueError, match="invalid_lookup_payload"):
        normalise_lookup_payload("ieee_oui", ["001122", 24])
