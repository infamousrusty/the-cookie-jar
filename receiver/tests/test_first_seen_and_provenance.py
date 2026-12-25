"""First-seen devices through an index (S2) and lookup provenance (S8).

Two properties of the index are checked here that the rest of the suite takes
for granted:

* telling whether a device has been seen before costs one index probe per
  device in the upload, whatever the index already holds;
* every observation records which lookup data labelled it, so a label can be
  traced to the list that produced it after that list has changed.

And one of the lists themselves: a list from somebody else's repository is
loaded only if it is pinned to its content.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager

import pytest
from hypothesis import given
from hypothesis import strategies as st

from wardrive_receiver import database as database_module
from wardrive_receiver.database import (
    DB_SCHEMA_VERSION,
    WardriveDatabase,
    device_key,
    lookup_fingerprint,
)
from wardrive_receiver.enrichment import OfflineRegistry
from wardrive_receiver.lookup_lists import (
    load_persisted_lists,
    public_lookup_list,
    require_pin,
    verify_document,
)

RULE = {
    "id": "remote.test",
    "technology": "WIFI",
    "category": "REMOTE_TEST",
    "confidence": 0.9,
    "match": [{"field": "SSID", "operator": "equals", "value": "remote"}],
}
OTHER_RULE = {**RULE, "id": "remote.other", "category": "REMOTE_OTHER"}


def _rules_list(*rules: dict, enabled: bool = True) -> dict:
    return {
        "id": "b" * 32,
        "kind": "classification_rules",
        "enabled": enabled,
        "entries": list(rules),
    }


def _database(tmp_path, name: str = "index.sqlite3", **kwargs) -> WardriveDatabase:
    db = WardriveDatabase(tmp_path / name, **kwargs)
    db.initialize_sync()
    return db


_uploads = iter(range(1, 10_000))


def _ingest(db: WardriveDatabase, rows: list[dict], *, new_devices: bool = True):
    """Index ``rows`` as one upload; returns (upload id, what ingest returned)."""
    upload_id = f"{next(_uploads):032x}"
    payload = json.dumps({"observations": rows, "upload": upload_id}).encode()
    metadata = {
        "submission_id": upload_id,
        "received_at": "2026-10-12T00:02:00+00:00",
        "format": "json",
        "content_type": "application/json",
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
    }
    result = db.ingest_upload_sync(
        payload,
        metadata,
        f"incoming/2026-10-12/{upload_id}",
        include_new_devices=new_devices,
        records=rows,
    )
    return upload_id, result


def _new(db: WardriveDatabase, rows: list[dict]) -> list[tuple[str, str]]:
    _upload, (_count, devices) = _ingest(db, rows)
    return [(item["technology"], item["mac"]) for item in devices]


def _wifi(mac: str, **extra) -> dict:
    return {"MAC": mac, "Type": "WIFI", "SSID": "net", **extra}


def _rows(db: WardriveDatabase, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
    with db._connect() as connection:
        return connection.execute(sql, args).fetchall()


# -- what counts as the same device ---------------------------------------------


def test_a_device_is_new_once(tmp_path):
    db = _database(tmp_path)
    assert _new(db, [_wifi("AA:BB:CC:00:00:01")]) == [("WIFI", "AA:BB:CC:00:00:01")]
    assert _new(db, [_wifi("AA:BB:CC:00:00:01")]) == []
    assert _new(db, [_wifi("AA:BB:CC:00:00:02")]) == [("WIFI", "AA:BB:CC:00:00:02")]


@pytest.mark.parametrize(
    "again",
    [
        "aa:bb:cc:00:00:01",
        "Aa:Bb:Cc:00:00:01",
        " AA:BB:CC:00:00:01 ",
        "\tAA:BB:CC:00:00:01\r\n",
        "\x0b\x0cAA:BB:CC:00:00:01",
    ],
)
def test_case_and_surrounding_white_space_do_not_make_a_new_device(tmp_path, again):
    db = _database(tmp_path)
    _new(db, [_wifi("AA:BB:CC:00:00:01")])
    assert _new(db, [_wifi(again)]) == []


@pytest.mark.parametrize(
    "stored",
    ["aa:bb:cc:00:00:01", " AA:BB:CC:00:00:01", "AA:BB:CC:00:00:01\t", "aA:bB:cC:00:00:01\n"],
)
def test_it_does_not_matter_which_form_was_stored_first(tmp_path, stored):
    db = _database(tmp_path)
    _new(db, [_wifi(stored)])
    assert _new(db, [_wifi("AA:BB:CC:00:00:01")]) == []


def test_the_same_address_on_another_technology_is_another_device(tmp_path):
    db = _database(tmp_path)
    _new(db, [_wifi("AA:BB:CC:00:00:01")])
    assert _new(db, [{"MAC": "AA:BB:CC:00:00:01", "Type": "BLE"}]) == [("BLE", "AA:BB:CC:00:00:01")]
    assert _new(db, [{"MAC": "aa:bb:cc:00:00:01", "Type": "BLE"}]) == []


def test_a_device_repeated_within_one_upload_is_reported_once(tmp_path):
    db = _database(tmp_path)
    rows = [_wifi("AA:BB:CC:00:00:01"), _wifi("aa:bb:cc:00:00:01 "), _wifi("AA:BB:CC:00:00:02")]
    assert _new(db, rows) == [("WIFI", "AA:BB:CC:00:00:01"), ("WIFI", "AA:BB:CC:00:00:02")]


def test_a_row_without_an_address_is_not_a_device(tmp_path):
    db = _database(tmp_path)
    assert _new(db, [{"Type": "WIFI", "SSID": "no-address"}, _wifi("   ")]) == []
    # And such rows, once stored, do not make a later blank one "known" or "new".
    assert _new(db, [{"Type": "WIFI", "SSID": "still-none"}]) == []


@pytest.mark.parametrize("odd", ["Émile's phone", "\u00a0AA:BB:CC:00:00:09\u00a0", "aa\u2003bb"])
def test_an_address_that_is_not_hexadecimal_is_matched_as_it_was_received(tmp_path, odd):
    """Whatever the field held, the same text a second time is the same device."""
    db = _database(tmp_path)
    assert len(_new(db, [_wifi(odd)])) == 1
    assert _new(db, [_wifi(odd)]) == []
    assert _new(db, [_wifi(odd), _wifi(odd)]) == []


def test_two_rows_of_one_upload_are_one_device_exactly_when_two_uploads_would_be(tmp_path):
    """Within an upload the comparison is made here, across uploads by SQLite.

    The two must agree, or the answer would depend on how a capture happened to
    be split into uploads. Letters outside ASCII are where they could differ.
    """
    pair = [_wifi("Émile"), _wifi("émile")]
    together = _database(tmp_path, "together.sqlite3")
    assert len(_new(together, pair)) == 2
    apart = _database(tmp_path, "apart.sqlite3")
    assert len(_new(apart, pair[:1])) + len(_new(apart, pair[1:])) == 2
    for db in (together, apart):
        assert _new(db, pair) == []


def test_a_device_is_new_again_once_everything_seen_of_it_is_deleted(tmp_path):
    """Nothing about a device outlives its observations: no side table to forget."""
    db = _database(tmp_path)
    first, _result = _ingest(db, [_wifi("AA:BB:CC:00:00:01")])
    second, _result = _ingest(db, [_wifi("AA:BB:CC:00:00:01"), _wifi("AA:BB:CC:00:00:02")])
    assert db.delete_upload_sync(first)
    assert _new(db, [_wifi("AA:BB:CC:00:00:01")]) == []  # still in the second upload
    assert db.delete_upload_sync(second)
    third, (_count, devices) = _ingest(db, [_wifi("AA:BB:CC:00:00:02")])
    assert [item["mac"] for item in devices] == ["AA:BB:CC:00:00:02"]
    assert third != second


def test_a_replayed_upload_reports_nothing_and_writes_nothing(tmp_path):
    db = _database(tmp_path)
    rows = [_wifi("AA:BB:CC:00:00:01")]
    upload_id = "c" * 32
    payload = b"replayed"
    metadata = {
        "submission_id": upload_id,
        "received_at": "2026-10-12T00:02:00+00:00",
        "format": "json",
        "content_type": "application/json",
    }
    path = f"incoming/2026-10-12/{upload_id}"
    assert db.ingest_upload_sync(payload, metadata, path, records=rows) == 1
    before = _rows(db, "SELECT COUNT(*) FROM observations")[0][0]
    assert db.ingest_upload_sync(payload, metadata, path, records=rows) == 1
    assert _rows(db, "SELECT COUNT(*) FROM observations")[0][0] == before
    assert len(db.lookup_sets_sync()) == 1


def test_what_is_reported_for_a_new_device(tmp_path):
    db = _database(tmp_path)
    _upload, (count, devices) = _ingest(
        db, [_wifi(" AA:BB:CC:00:00:01 ", RSSI=-61, FirstSeen="2026-10-12 01:01:00")]
    )
    assert count == 1
    assert devices == [
        {
            "mac": "AA:BB:CC:00:00:01",
            "technology": "WIFI",
            "radio_type": "WIFI",
            "detection_category": "WIFI_ACCESS_POINT",
            "vendor_name": None,
            "timestamp": devices[0]["timestamp"],
            "rssi": -61.0,
            "ssid": "net",
        }
    ]
    assert devices[0]["timestamp"].startswith("2026-10-12T01:01:00")


def test_without_the_flag_ingest_answers_with_a_count_as_before(tmp_path):
    db = _database(tmp_path)
    _upload, result = _ingest(db, [_wifi("AA:BB:CC:00:00:01")], new_devices=False)
    assert result == 1


# -- what it costs ----------------------------------------------------------------


class _Traced:
    """Record every statement a database object runs, with its values filled in."""

    def __init__(self, db: WardriveDatabase, monkeypatch) -> None:
        self.statements: list[str] = []
        original = db._connect

        @contextmanager
        def traced():
            with original() as connection:
                connection.set_trace_callback(self.statements.append)
                yield connection

        monkeypatch.setattr(db, "_connect", traced)

    def reading_observations(self) -> list[str]:
        return [
            statement
            for statement in self.statements
            if statement.lstrip().upper().startswith("SELECT") and "FROM observations" in statement
        ]


def test_each_candidate_is_one_probe_of_the_device_index(tmp_path, monkeypatch):
    db = _database(tmp_path)
    for batch in range(5):
        _ingest(db, [_wifi(f"AA:BB:CC:00:{batch:02X}:{n:02X}") for n in range(40)])
    traced = _Traced(db, monkeypatch)
    rows = [
        _wifi("AA:BB:CC:00:00:01"),  # known
        _wifi("aa:bb:cc:00:00:01"),  # the same device again
        _wifi("AA:BB:CC:FF:00:01"),  # new
        {"Type": "WIFI", "SSID": "no-address"},  # not a device
        {"MAC": "AA:BB:CC:00:00:01", "Type": "BLE"},  # new on another technology
    ]
    assert len(_new(db, rows)) == 2
    reads = traced.reading_observations()
    # Three distinct devices in the upload, however much is indexed: one read for
    # each, and for the two new ones another, whether their network ever asked
    # not to be mapped.
    assert len(reads) == 5
    with db._connect() as connection:
        for statement in reads:
            plan = " ".join(
                str(row["detail"]) for row in connection.execute(f"EXPLAIN QUERY PLAN {statement}")
            )
            # Every term is answered by an index: the key and the technology.
            assert (
                "INDEX idx_obs_address (<expr>=? AND technology=?)" in plan
                or "INDEX idx_obs_opted_out (<expr>=?)" in plan
            ), plan
            assert "SCAN" not in plan.upper(), plan


def test_without_its_index_the_lookup_fails_and_never_reads_the_table_instead(tmp_path):
    """The cost is a condition of the statement, not a hope about the planner."""
    db = _database(tmp_path)
    _ingest(db, [_wifi("AA:BB:CC:00:00:01")])
    with db._connect() as connection:
        connection.execute("DROP INDEX idx_obs_address")
    with pytest.raises(sqlite3.OperationalError):
        _ingest(db, [_wifi("AA:BB:CC:00:00:02")])
    # The refused upload left nothing behind, and a start puts the index back.
    assert _rows(db, "SELECT COUNT(*) FROM uploads")[0][0] == 1
    assert _rows(db, "SELECT COUNT(*) FROM observations")[0][0] == 1
    db.initialize_sync()
    assert _new(db, [_wifi("AA:BB:CC:00:00:02")]) == [("WIFI", "AA:BB:CC:00:00:02")]


def test_nothing_reads_the_index_for_devices_unless_asked(tmp_path, monkeypatch):
    db = _database(tmp_path)
    _ingest(db, [_wifi("AA:BB:CC:00:00:01")])
    traced = _Traced(db, monkeypatch)
    _ingest(db, [_wifi("AA:BB:CC:00:00:02")], new_devices=False)
    assert traced.reading_observations() == []


@given(st.text(alphabet=st.characters(max_codepoint=127), max_size=40))
def test_the_python_form_of_a_device_key_is_the_one_sqlite_computes(text):
    """For ASCII, which is all a hardware address can be, the two agree exactly.

    Beyond ASCII the comparison with a stored value is left to SQLite on both
    sides, so it does not depend on this.
    """
    connection = sqlite3.connect(":memory:")
    try:
        (computed,) = connection.execute(
            f"SELECT {database_module._CANDIDATE_KEY_SQL}", (text,)
        ).fetchone()
    finally:
        connection.close()
    assert device_key(text) == computed


# -- upgrading an index made by the previous version -----------------------------


def _as_version_8(db: WardriveDatabase) -> None:
    with db._connect() as connection:
        connection.execute("DROP INDEX idx_obs_address")
        connection.execute("ALTER TABLE observations DROP COLUMN lookup_set_id")
        connection.execute("DROP TABLE lookup_sets")
        connection.execute("UPDATE meta SET value='8' WHERE key='schema_version'")


def test_an_index_from_the_previous_version_is_upgraded_in_place(tmp_path):
    db = _database(tmp_path)
    _ingest(db, [_wifi("AA:BB:CC:00:00:01"), _wifi("aa:bb:cc:00:00:02")])
    _as_version_8(db)

    upgraded = _database(tmp_path)
    assert _rows(upgraded, "SELECT value FROM meta WHERE key='schema_version'")[0][0] == str(
        DB_SCHEMA_VERSION
    )
    assert DB_SCHEMA_VERSION == 9
    # Rows labelled before this was recorded say so; nothing is guessed for them.
    assert {row[0] for row in _rows(upgraded, "SELECT lookup_set_id FROM observations")} == {None}
    assert upgraded.lookup_sets_sync() == []
    # Devices indexed by the old version are known to the new lookup.
    assert _new(upgraded, [_wifi("AA:BB:CC:00:00:02"), _wifi("AA:BB:CC:00:00:03")]) == [
        ("WIFI", "AA:BB:CC:00:00:03")
    ]
    # Opening it again changes nothing.
    again = _database(tmp_path)
    assert len(again.lookup_sets_sync()) == 1


def test_an_older_address_index_is_replaced_and_not_kept_beside_the_new_one(tmp_path):
    db = _database(tmp_path)
    _ingest(db, [_wifi("AA:BB:CC:00:00:01")])
    with db._connect() as connection:
        connection.execute("DROP INDEX idx_obs_address")
        connection.execute(
            "CREATE INDEX idx_obs_device_key ON observations"
            f"(technology, {database_module._DEVICE_KEY_SQL})"
        )
    upgraded = _database(tmp_path)
    names = {row[0] for row in _rows(upgraded, "SELECT name FROM sqlite_master WHERE type='index'")}
    assert "idx_obs_address" in names and "idx_obs_device_key" not in names
    assert _new(upgraded, [_wifi("aa:bb:cc:00:00:01"), _wifi("AA:BB:CC:00:00:02")]) == [
        ("WIFI", "AA:BB:CC:00:00:02")
    ]


# -- which lookup data labelled an observation ---------------------------------------


def test_every_observation_records_the_lookup_data_that_labelled_it(tmp_path):
    db = _database(tmp_path)
    assert db.lookup_sets_sync() == []  # nothing is recorded until something is labelled
    _ingest(db, [_wifi("AA:BB:CC:00:00:01"), _wifi("AA:BB:CC:00:00:02")])
    (recorded,) = db.lookup_sets_sync()
    assert recorded["sha256"] == db.lookup_sha256
    assert recorded["current"] is True
    assert recorded["entries"] == db.lookup_counts
    assert set(recorded["entries"]) == {"oui", "company_ids", "service_uuids", "rules"}
    assert {row[0] for row in _rows(db, "SELECT lookup_set_id FROM observations")} == {
        recorded["id"]
    }
    assert db.get_observation_sync(1)["lookup_set_id"] == recorded["id"]


def test_a_changed_list_is_a_new_set_and_older_observations_keep_theirs(tmp_path):
    db = _database(tmp_path)
    _ingest(db, [_wifi("AA:BB:CC:00:00:01", SSID="remote")])
    before = db.lookup_sha256

    db.reload_lookup_lists_sync([_rules_list(RULE)])
    assert db.lookup_sha256 != before
    _ingest(db, [_wifi("AA:BB:CC:00:00:02", SSID="remote")])

    first, second = db.lookup_sets_sync()
    assert (first["sha256"], first["current"]) == (before, False)
    assert (second["sha256"], second["current"]) == (db.lookup_sha256, True)
    labelled = {
        row["mac"]: (row["detection_category"], row["lookup_set_id"])
        for row in _rows(db, "SELECT mac,detection_category,lookup_set_id FROM observations")
    }
    # The same network name, labelled differently, and each row says by what.
    assert labelled == {
        "AA:BB:CC:00:00:01": ("WIFI_ACCESS_POINT", first["id"]),
        "AA:BB:CC:00:00:02": ("REMOTE_TEST", second["id"]),
    }

    # Going back to the earlier data is the earlier set, not a third one.
    db.reload_lookup_lists_sync([])
    _ingest(db, [_wifi("AA:BB:CC:00:00:03", SSID="remote")])
    assert [item["current"] for item in db.lookup_sets_sync()] == [True, False]
    assert (
        _rows(db, "SELECT lookup_set_id FROM observations WHERE mac='AA:BB:CC:00:00:03'")[0][0]
        == (first["id"])
    )


def _fingerprint(tmp_path, name: str, lists: list[dict]) -> str:
    return WardriveDatabase(tmp_path / name, lookup_lists=lists).lookup_sha256


def test_any_change_that_could_alter_a_label_changes_the_digest(tmp_path):
    def oui(vendor: str, prefix: str = "001122") -> dict:
        return {
            "id": "a" * 32,
            "kind": "ieee_oui",
            "enabled": True,
            "entries": [{"prefix": prefix, "bits": "24", "vendor": vendor, "registry": "Test"}],
        }

    def companies(name: str) -> dict:
        return {
            "id": "c" * 32,
            "kind": "bluetooth_company_ids",
            "enabled": True,
            "entries": [{"company_id": "0x0ABC", "name": name}],
        }

    def services(name: str) -> dict:
        return {
            "id": "d" * 32,
            "kind": "bluetooth_service_uuids",
            "enabled": True,
            "entries": [{"uuid": "FEAA", "name": name}],
        }

    variants = {
        "packaged only": [],
        "a vendor": [oui("Vendor A")],
        "that vendor renamed": [oui("Vendor B")],
        "another prefix": [oui("Vendor A", "001123")],
        "a company": [companies("Company A")],
        "that company renamed": [companies("Company B")],
        "a service": [services("Service A")],
        "that service renamed": [services("Service B")],
        "a rule": [_rules_list(RULE)],
        "two rules": [_rules_list(RULE, OTHER_RULE)],
        "the two in the other order": [_rules_list(OTHER_RULE, RULE)],
    }
    digests = {
        name: _fingerprint(tmp_path, f"{index}.sqlite3", lists)
        for index, (name, lists) in enumerate(variants.items())
    }
    assert len(set(digests.values())) == len(variants), digests
    for digest in digests.values():
        assert len(digest) == 64 and digest == digest.lower()


def test_what_cannot_alter_a_label_does_not_change_the_digest(tmp_path):
    packaged = _fingerprint(tmp_path, "a.sqlite3", [])
    # A list that is switched off labels nothing.
    assert _fingerprint(tmp_path, "b.sqlite3", [_rules_list(RULE, enabled=False)]) == packaged
    # The same data loaded twice, or under another list id, is the same data.
    again = {**_rules_list(RULE), "id": "e" * 32, "name": "Same rules, another name"}
    assert _fingerprint(tmp_path, "c.sqlite3", [_rules_list(RULE)]) == _fingerprint(
        tmp_path, "d.sqlite3", [again]
    )


def test_the_digest_is_taken_over_the_data_in_a_fixed_form():
    registry = OfflineRegistry(
        {"001122": {"vendor": "V", "registry": "T", "updated_at": "", "bits": "24"}},
        {76: {"name": "C", "registry": "T", "updated_at": ""}},
        {"FEAA": {"name": "S", "registry": "T", "updated_at": ""}},
    )
    digest, counts = lookup_fingerprint(registry, [RULE])
    assert counts == {"oui": 1, "company_ids": 1, "service_uuids": 1, "rules": 1}
    canonical = json.dumps(
        {
            "schema": 1,
            "oui": registry.oui,
            "company_ids": {"76": registry.company_ids[76]},
            "service_uuids": registry.service_uuids,
            "rules": [RULE],
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    assert digest == hashlib.sha256(canonical.encode()).hexdigest()
    # Insertion order of the tables is not part of the data.
    reordered = OfflineRegistry(
        dict(reversed(list(registry.oui.items()))), registry.company_ids, registry.service_uuids
    )
    assert lookup_fingerprint(reordered, [RULE])[0] == digest


def test_a_set_outlives_its_observations_and_holds_nothing_from_them(tmp_path):
    db = _database(tmp_path)
    upload_id, _result = _ingest(db, [_wifi("AA:BB:CC:00:00:01", SSID="canary-network-name")])
    assert db.delete_upload_sync(upload_id)
    (recorded,) = db.lookup_sets_sync()
    assert recorded["current"] is True
    stored = _rows(db, "SELECT sha256,first_used_at,summary_json FROM lookup_sets")
    text = json.dumps([tuple(row) for row in stored])
    assert "canary-network-name" not in text
    assert "AA:BB:CC" not in text.upper()
    assert set(json.loads(stored[0]["summary_json"])) == {
        "oui",
        "company_ids",
        "service_uuids",
        "rules",
    }


def _pending(db: WardriveDatabase, migration: str) -> None:
    with db._connect() as connection:
        connection.execute(
            """INSERT OR REPLACE INTO migration_state
            (migration_key,state,cursor,rows_processed,started_at,updated_at,completed_at)
            VALUES(?,'pending',0,0,'2026-10-12T00:00:00+00:00','2026-10-12T00:00:00+00:00',NULL)""",
            (migration,),
        )


def test_relabelling_with_the_data_in_effect_records_that_data(tmp_path):
    db = _database(tmp_path)
    _ingest(db, [_wifi("AA:BB:CC:00:00:01", SSID="remote"), _wifi("AA:BB:CC:00:00:02")])
    (first,) = db.lookup_sets_sync()
    db.reload_lookup_lists_sync([_rules_list(RULE)])
    _pending(db, "sprint3_enrichment_v1")
    assert db.backfill_sprint3_batch_sync(1) == {
        "done": False,
        "updated": 1,
        "last_id": 1,
        "errors": 0,
    }
    # Half done: one row says the new data, the other still says the old.
    _old, new = db.lookup_sets_sync()
    assert [row[0] for row in _rows(db, "SELECT lookup_set_id FROM observations ORDER BY id")] == [
        new["id"],
        first["id"],
    ]
    while not db.backfill_sprint3_batch_sync(10)["done"]:
        pass
    labelled = _rows(db, "SELECT detection_category,lookup_set_id FROM observations ORDER BY id")
    assert [tuple(row) for row in labelled] == [
        ("REMOTE_TEST", new["id"]),
        ("WIFI_ACCESS_POINT", new["id"]),
    ]


def test_a_backfill_with_nothing_to_do_records_no_set(tmp_path):
    db = _database(tmp_path)
    _pending(db, "sprint3_enrichment_v1")
    assert db.backfill_sprint3_batch_sync(10)["done"] is True
    assert db.lookup_sets_sync() == []


def test_relabelling_with_the_packaged_data_alone_is_not_recorded_as_anything_else(tmp_path):
    """The older migration ignores local and cached lists, so it must not claim them."""
    db = _database(tmp_path, lookup_lists=[_rules_list(RULE)])
    _ingest(db, [_wifi("AA:BB:CC:00:00:01", SSID="remote")])
    assert _rows(db, "SELECT lookup_set_id FROM observations")[0][0] is not None
    _pending(db, "canonical_reclassification_v3")
    while not db.backfill_category_batch_sync(10)["done"]:
        pass
    assert _rows(db, "SELECT lookup_set_id FROM observations")[0][0] is None


# -- remote lists must be pinned ------------------------------------------------------

PIN = hashlib.sha256(b"the pinned document").hexdigest()
URL = "https://raw.githubusercontent.com/example/registry/0123456789abcdef/list.json"


def _persisted(**changes) -> dict:
    item = {
        "id": "a" * 32,
        "name": "Remote vendors",
        "kind": "ieee_oui",
        "url": URL,
        "expected_sha256": PIN,
        "sha256": PIN,
        "enabled": True,
        "entries": [{"prefix": "001122", "bits": 24, "vendor": "Remote Vendor"}],
    }
    item.update(changes)
    return {"items": [item]}


def test_a_pinned_list_whose_cached_content_is_what_was_pinned_is_loaded():
    (loaded,) = load_persisted_lists(_persisted())
    assert loaded["expected_sha256"] == PIN
    assert loaded["sha256"] == PIN
    assert loaded["allow_unpinned"] is False
    assert loaded["entries"][0]["vendor"] == "Remote Vendor"
    assert public_lookup_list(loaded)["pinned"] is True


def test_a_pin_is_compared_whatever_case_it_was_written_in():
    assert len(load_persisted_lists(_persisted(expected_sha256=PIN.upper()))) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"expected_sha256": ""},
        {"expected_sha256": None},
        {"expected_sha256": "", "sha256": ""},
        {"expected_sha256": "", "allow_unpinned": "true"},
        {"expected_sha256": "", "allow_unpinned": 1},
        {"expected_sha256": "", "allow_unpinned": "yes"},
    ],
)
def test_a_list_without_a_pin_is_not_loaded(changes):
    assert load_persisted_lists(_persisted(**changes)) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"sha256": hashlib.sha256(b"another document").hexdigest()},
        {"sha256": ""},
        {"sha256": None},
        {"expected_sha256": "not-a-digest"},
        {"sha256": "not-a-digest"},
    ],
)
def test_a_pinned_list_whose_cached_content_is_something_else_is_not_loaded(changes):
    assert load_persisted_lists(_persisted(**changes)) == []


def test_an_unpinned_list_needs_the_administrators_explicit_word():
    (loaded,) = load_persisted_lists(_persisted(expected_sha256="", allow_unpinned=True))
    assert loaded["expected_sha256"] == ""
    assert loaded["allow_unpinned"] is True
    assert public_lookup_list(loaded)["pinned"] is False


def test_the_explicit_word_does_not_excuse_a_pin_that_does_not_match():
    changes = {"allow_unpinned": True, "sha256": hashlib.sha256(b"other").hexdigest()}
    assert load_persisted_lists(_persisted(**changes)) == []


def test_one_refused_list_does_not_take_the_others_with_it():
    good = _persisted()["items"][0]
    unpinned = {**good, "id": "b" * 32, "expected_sha256": ""}
    loaded = load_persisted_lists({"items": [unpinned, good]})
    assert [item["id"] for item in loaded] == ["a" * 32]


def test_require_pin():
    assert require_pin(PIN.upper()) == PIN
    assert require_pin("", allow_unpinned=True) == ""
    assert require_pin(PIN, allow_unpinned=True) == PIN
    for missing in ("", None, "   "):
        with pytest.raises(ValueError, match="lookup_pin_required"):
            require_pin(missing)
    with pytest.raises(ValueError, match="invalid_lookup_sha256"):
        require_pin("xyz", allow_unpinned=True)


def test_a_fetched_document_is_held_to_its_pin_before_it_is_parsed():
    document = b"the pinned document"
    assert verify_document(document, PIN) == PIN
    with pytest.raises(ValueError, match="lookup_pin_mismatch"):
        verify_document(document + b" ", PIN)
    # With no pin (the administrator's explicit choice) the digest is still
    # returned, so that what was loaded is on record.
    assert verify_document(document, "") == PIN
