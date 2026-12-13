"""Tests for the file-backed, tamper-evident acceptance ledger."""

import pytest

from biscuit_bridge import legal
from biscuit_bridge.acceptance import AcceptanceError, AcceptanceLedger
from biscuit_bridge.legal import AcceptanceRecord


def _rec(device="node-01", region="uk_eu", by="Jane"):
    v = legal.variant_for(region)
    return AcceptanceRecord(
        device_id=device,
        region=region,
        terms_version=v.version,
        terms_sha256=v.sha256,
        accepted_by=by,
        accepted_at="2026-12-13T10:00:00.000+00:00",
        source="test",
    )


def test_empty_ledger(tmp_path):
    led = AcceptanceLedger(str(tmp_path / "acc.jsonl"))
    assert led.entries() == []
    assert led.verify() is True
    assert led.is_accepted("node-01", "uk_eu") is False


def test_record_then_accepted(tmp_path):
    led = AcceptanceLedger(str(tmp_path / "acc.jsonl"))
    entry = led.record(_rec())
    assert entry["record_hash"]
    assert led.verify() is True
    assert led.is_accepted("node-01", "uk_eu") is True
    assert led.is_accepted("node-01", "us") is False


def test_multiple_records_chain(tmp_path):
    led = AcceptanceLedger(str(tmp_path / "acc.jsonl"))
    led.record(_rec(device="node-01"))
    led.record(_rec(device="node-02"))
    assert led.verify() is True
    assert led.is_accepted("node-01", "uk_eu")
    assert led.is_accepted("node-02", "uk_eu")


def test_tampered_ledger_fails_closed(tmp_path):
    path = tmp_path / "acc.jsonl"
    led = AcceptanceLedger(str(path))
    led.record(_rec(device="node-01"))
    led.record(_rec(device="node-02"))
    # Edit the first line's content on disk.
    lines = path.read_text().splitlines()
    lines[0] = lines[0].replace("Jane", "Mallory")
    path.write_text("\n".join(lines) + "\n")
    assert led.verify() is False
    # Fail closed: a broken ledger means "not accepted", even for an untouched row.
    assert led.is_accepted("node-02", "uk_eu") is False


def test_refuses_to_append_to_broken_ledger(tmp_path):
    path = tmp_path / "acc.jsonl"
    led = AcceptanceLedger(str(path))
    led.record(_rec(device="node-01"))
    path.write_text(path.read_text().replace("Jane", "Mallory"))
    with pytest.raises(AcceptanceError):
        led.record(_rec(device="node-03"))


def test_garbage_line_raises(tmp_path):
    path = tmp_path / "acc.jsonl"
    path.write_text("not json\n")
    led = AcceptanceLedger(str(path))
    with pytest.raises(AcceptanceError):
        led.entries()
