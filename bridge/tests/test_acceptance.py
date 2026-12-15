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


# -- a ledger that cannot be read at all ---------------------------------------------


def _write_invalid_json(path):
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{not json\n")


def _write_a_list(path):
    with path.open("a", encoding="utf-8") as fh:
        fh.write("[]\n")


def _write_a_number(path):
    with path.open("a", encoding="utf-8") as fh:
        fh.write("1\n")


def _write_bytes_that_are_not_text(path):
    with path.open("ab") as fh:
        fh.write(b"\xff\xfe\x00\n")


UNREADABLE = [_write_invalid_json, _write_a_list, _write_a_number, _write_bytes_that_are_not_text]


@pytest.mark.parametrize("damage", UNREADABLE, ids=lambda f: f.__name__.strip("_"))
def test_an_unreadable_ledger_accepts_nothing_and_does_not_raise(tmp_path, damage, caplog):
    """The runner asks this for every status report and every attack command."""
    path = tmp_path / "acc.jsonl"
    led = AcceptanceLedger(str(path))
    led.record(_rec(device="node-01"))
    damage(path)
    damaged = path.read_bytes()

    with caplog.at_level("ERROR", logger="biscuit_bridge.acceptance"):
        assert led.is_accepted("node-01", "uk_eu") is False
    assert any("treating as not accepted" in r.getMessage() for r in caplog.records)
    assert led.verify() is False

    # Reading it directly, and adding to it, still say what is wrong.
    with pytest.raises(AcceptanceError):
        led.entries()
    with pytest.raises(AcceptanceError):
        led.record(_rec(device="node-02"))
    assert path.read_bytes() == damaged


def test_a_ledger_the_process_may_not_read_accepts_nothing(tmp_path, monkeypatch):
    path = tmp_path / "acc.jsonl"
    led = AcceptanceLedger(str(path))
    led.record(_rec(device="node-01"))

    def denied(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr("builtins.open", denied)
    assert led.is_accepted("node-01", "uk_eu") is False
    assert led.verify() is False


def test_blank_lines_between_entries_are_ignored(tmp_path):
    path = tmp_path / "acc.jsonl"
    led = AcceptanceLedger(str(path))
    led.record(_rec(device="node-01"))
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n   \n")
    led.record(_rec(device="node-02"))
    assert len(led.entries()) == 2
    assert led.verify() is True
