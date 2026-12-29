"""Findings of another detector, as the phone app sends them.

``tests/fixtures/phone_findings.v1.json`` is one table for both ends. The app's half is
``phone/app/src/test``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from service_helpers import bearer, make_config, run, with_ingest

from wardrive_receiver import exchange, phone
from wardrive_receiver.classification import is_shipped
from wardrive_receiver.database import normalise_record
from wardrive_receiver.models import LABEL
from wardrive_receiver.parser import ParserLimits, PayloadError, parse_upload
from wardrive_receiver.service.ingest import INGEST_PATH

TABLE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "phone_findings.v1.json"
CONTRACT = json.loads(TABLE.read_text(encoding="utf-8"))
CASES = [case for case in CONTRACT["cases"] if case["sent"]]
FINDING = CASES[0]["sent"]


def _file(*findings, **changes):
    document = {**CONTRACT["file"], "findings": list(findings), **changes}
    return json.dumps({name: value for name, value in document.items() if value != "gone"}).encode()


def _read(*findings, **changes):
    return parse_upload(_file(*findings, **changes), "application/json")


def _stored(finding):
    (record,) = _read(finding).records
    return normalise_record(record, "u" * 32, 1)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_each_finding_is_one_observation(case):
    row = _stored(case["sent"])
    assert {name: row[name] for name in case["stored"]} == case["stored"]
    assert row["timestamp"].startswith("2026-12-28T")
    assert row["source_collection"] == "phone"


@pytest.mark.parametrize("level", phone.LEVELS)
def test_a_claim_is_weak_evidence_whatever_level_the_detector_gave_it(level):
    row = _stored({**FINDING, "level": level})
    assert row["classification_confidence"] == phone.CONFIDENCE
    assert row["classification_rule_id"] == phone.RULE
    assert json.loads(row["classification_evidence"]) == [
        "claimed-by:com.flockyou",
        f"its-level:{level}",
    ]
    assert is_shipped(row["classification_rule_id"], row["detection_category"])


def test_a_name_in_a_finding_makes_no_more_of_it():
    row = _stored({**FINDING, "kind": "ROGUE_AP", "name": "Flipper Zero", "network": "FLOCK-1"})
    assert row["detection_category"] == "ROGUE_AP"
    assert row["classification_confidence"] == phone.CONFIDENCE


def test_a_kind_that_is_not_known_is_kept_in_the_record_only():
    row = _stored({**FINDING, "kind": "SOMEBODYS_NAME"})
    assert row["detection_category"] == "OTHER"
    assert json.loads(row["raw_json"])["claimedKind"] == "SOMEBODYS_NAME"


def test_every_category_has_the_form_of_one():
    categories = {*phone._KINDS_AS_THEY_ARE, *phone._KINDS_OF_OURS.values()}
    assert all(map(LABEL.fullmatch, categories | {*phone._ANOMALIES.values()}))
    assert not phone._KINDS_AS_THEY_ARE & phone._KINDS_OF_OURS.keys()
    assert phone._ANOMALIES.keys() == phone.RADIOS.keys() - {"BLUETOOTH_LE"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event", "other"),
        ("event", ["device"]),
        ("time", "2026-12-28T00:00:00Z"),
        ("time", 12),
        ("time", True),
        ("radio", "ZIGBEE"),
        ("radio", {}),
        ("level", "SEVERE"),
        ("kind", "lower"),
        ("kind", "A" * 65),
        ("method", "A B"),
        ("id", "x" * 65),
        ("id", "a/b"),
        ("score", 101),
        ("address", "02:00:5e:00:53:01"),
        ("address", "flood:1"),
        ("name", ""),
        ("name", "x" * 129),
        ("name", "a\nb"),
        ("network", "a\u2028b"),
        ("maker", 5),
        ("rssi", 21),
        ("rssi", -60.5),
        ("latitude", 91),
        ("latitude", None),
        ("longitude", "1"),
        ("description", "Near 1 Example Street"),
    ],
)
def test_a_field_with_something_else_in_it_is_refused(field, value):
    place = {"latitude": 1.0, "longitude": 1.0}
    with pytest.raises(PayloadError, match=r"^invalid_phone_finding$"):
        _read({**FINDING, **place, field: value})


@pytest.mark.parametrize("field", ["event", "time", "radio", "level", "kind"])
def test_what_every_finding_needs(field):
    with pytest.raises(PayloadError, match=r"^invalid_phone_finding$"):
        _read({name: value for name, value in FINDING.items() if name != field})


def test_half_a_position_is_none():
    with pytest.raises(PayloadError, match=r"^invalid_phone_finding$"):
        _read({**FINDING, "latitude": 1.0})


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"version": 2}, "unsupported_phone_version"),
        ({"version": True}, "unsupported_phone_version"),
        ({"version": "gone"}, "unsupported_phone_version"),
        ({"detector": "com.example"}, "unknown_detector"),
        ({"detector": ["com.flockyou"]}, "unknown_detector"),
        ({"detector": "gone"}, "invalid_phone_file"),
        ({"findings": []}, "invalid_phone_file"),
        ({"findings": "gone"}, "invalid_phone_file"),
        ({"findings": [1]}, "invalid_phone_finding"),
        ({"phone": "Somebody's phone"}, "invalid_phone_file"),
    ],
)
def test_another_envelope_is_refused(changes, code):
    with pytest.raises(PayloadError, match=f"^{code}$"):
        _read(FINDING, **changes)


def test_the_limit_on_records_holds():
    limits = ParserLimits(max_records=2)
    assert parse_upload(_file(FINDING, FINDING), None, limits).count == 2
    with pytest.raises(PayloadError, match=r"^too_many_records$"):
        parse_upload(_file(FINDING, FINDING, FINDING), None, limits)


@pytest.mark.parametrize("detector", ["me", ["com.flockyou"], None, {}])
@pytest.mark.parametrize("level", ["x", ["HIGH"], None])
def test_a_record_that_only_says_it_is_a_finding_gets_nothing_by_it(detector, level):
    record = {
        "_source_format": phone.FORMAT,
        "detector": detector,
        "claimedLevel": level,
        "claimedKind": ["AIRTAG"],
        "recordType": "PHONE:ANOMALY",
        "radioType": "made up",
        "mac": "02:00:5E:00:53:01",
    }
    (found,) = parse_upload(json.dumps([record]).encode(), "application/json").records
    row = normalise_record(found, "u" * 32, 1)
    assert row["detection_category"] == "OTHER"
    assert row["classification_confidence"] == phone.CONFIDENCE
    assert json.loads(row["classification_evidence"]) == [
        "claimed-by:unknown",
        "its-level:unknown",
    ]


def test_a_share_safe_file_has_neither_addresses_nor_names_of_a_finding():
    row = _stored({**CASES[1]["sent"], "kind": "SOMEBODYS_NAME"})
    (shared,) = exchange.share_safe([row], 2)
    text = json.dumps(shared, ensure_ascii=False)
    assert "Café" not in text and "5E:00:53" not in text and "SOMEBODYS_NAME" not in text


def test_a_file_arrives_once_however_often_it_is_sent(tmp_path):
    payload = _file(*(case["sent"] for case in CASES))

    async def body(client, receiver):
        _, token = await receiver.add_source("Phone")
        headers = {
            **bearer(token),
            "Content-Type": "application/json",
            "Idempotency-Key": "a" * 64,
        }
        welcome = await (await client.get(INGEST_PATH, headers=bearer(token))).json()
        assert welcome["phone_versions"] == [phone.VERSION]
        for status in ("accepted", "duplicate"):
            response = await client.post(INGEST_PATH, data=payload, headers=headers)
            answer = await response.json()
            assert (response.status, answer["status"]) == (200, status)
            assert (answer["records"], answer["format"]) == (len(CASES), "json")
        assert (await receiver.status())["uploads"] == 1

    run(with_ingest(make_config(tmp_path), body))
