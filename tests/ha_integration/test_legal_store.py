"""The integration's acceptance record on disk, on its own (no core needed).

``legal_store`` is the file side of the terms interlock: the terms text shown
to the person, and the append-only, hash-chained record of who accepted it.
The rule these tests pin is that the record is read fail-closed: whatever is
wrong with the file, the answer is "not accepted" and nothing is appended.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from custom_components.the_cookie_jar import legal_store
from custom_components.the_cookie_jar.const import ACCEPTANCE_LOG_FILENAME, AUDIT_LOG_FILENAME
from custom_components.the_cookie_jar.core import legal
from custom_components.the_cookie_jar.legal_store import (
    AcceptanceLedger,
    LedgerError,
    append_audit_line,
    load_terms_text,
    terms_text_matches_anchor,
)

DEVICE = "AA:BB:CC:DD:EE:FF"


@pytest.fixture
def ledger(tmp_path) -> AcceptanceLedger:
    return AcceptanceLedger(str(tmp_path))


def accept(ledger: AcceptanceLedger, device: str = DEVICE, region: str = "uk_eu") -> dict:
    return ledger.record(device_id=device, region=region, accepted_by="Jane Doe")


# -- the terms text -----------------------------------------------------------------


@pytest.mark.parametrize("region", sorted(legal.REGIONS))
def test_the_packaged_terms_are_the_text_their_anchor_names(region):
    text = load_terms_text(region)
    assert len(text) > 500  # the terms, not a placeholder
    assert legal.text_sha256(text) == legal.TERMS[region].sha256
    assert terms_text_matches_anchor(region) is True


def test_an_unknown_region_gets_the_international_terms():
    assert load_terms_text("atlantis") == load_terms_text("international")
    assert terms_text_matches_anchor("atlantis") is True


def test_missing_terms_are_reported_and_can_never_match(tmp_path, monkeypatch):
    monkeypatch.setattr(legal_store, "_TERMS_DIR", tmp_path)
    assert load_terms_text("uk_eu").startswith("(terms file missing")
    assert terms_text_matches_anchor("uk_eu") is False


# -- an intact record ---------------------------------------------------------------


def test_no_record_means_nothing_is_accepted(ledger):
    assert ledger.entries() == []
    assert ledger.verify() is True
    assert ledger.is_accepted(DEVICE, "uk_eu") is False


def test_an_acceptance_counts_for_its_device_region_and_terms_version_only(ledger):
    written = accept(ledger)
    assert ledger.entries() == [written]
    assert ledger.is_accepted(DEVICE, "uk_eu") is True
    assert ledger.is_accepted(DEVICE, "us") is False
    assert ledger.is_accepted("11:22:33:44:55:66", "uk_eu") is False
    # A later version of the terms would have to be accepted again.
    current = legal.TERMS["uk_eu"].version
    assert ledger.is_accepted(DEVICE, "uk_eu", version=current) is True
    assert ledger.is_accepted(DEVICE, "uk_eu", version=current + 1) is False


def test_each_entry_is_chained_to_the_one_before(ledger):
    first = accept(ledger)
    second = accept(ledger, region="us")
    assert first["prev_hash"] == legal.GENESIS_HASH
    assert second["prev_hash"] == first["record_hash"]
    assert ledger.verify() is True
    assert ledger.is_accepted(DEVICE, "uk_eu") and ledger.is_accepted(DEVICE, "us")


def test_the_record_is_one_json_object_per_line_and_blank_lines_are_ignored(ledger):
    accept(ledger)
    with ledger.path.open("a", encoding="utf-8") as fh:
        fh.write("\n   \n")
    accept(ledger, region="us")
    assert len(ledger.entries()) == 2
    assert ledger.verify() is True


def test_the_record_is_made_in_a_configuration_folder_that_does_not_exist_yet(tmp_path):
    ledger = AcceptanceLedger(str(tmp_path / "not" / "yet"))
    accept(ledger)
    assert ledger.path.name == ACCEPTANCE_LOG_FILENAME
    assert ledger.is_accepted(DEVICE, "uk_eu") is True


# -- a damaged record ---------------------------------------------------------------


def edit_a_field(path: Path) -> None:
    path.write_text(path.read_text(encoding="utf-8").replace("Jane Doe", "Mallory"), "utf-8")


def remove_the_first_entry(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")


def swap_two_entries(path: Path) -> None:
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[1], lines[0]]) + "\n", encoding="utf-8")


def append_invalid_json(path: Path) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{not json\n")


def append_a_list(path: Path) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write("[]\n")


def append_a_number(path: Path) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write("1\n")


def append_bytes_that_are_not_text(path: Path) -> None:
    with path.open("ab") as fh:
        fh.write(b"\xff\xfe\x00\n")


def append_an_entry_with_no_chain(path: Path) -> None:
    variant = legal.TERMS["uk_eu"]
    with path.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "device_id": "11:22:33:44:55:66",
                    "region": "uk_eu",
                    "terms_version": variant.version,
                    "terms_sha256": variant.sha256,
                }
            )
            + "\n"
        )


DAMAGE = [
    edit_a_field,
    remove_the_first_entry,
    swap_two_entries,
    append_invalid_json,
    append_a_list,
    append_a_number,
    append_bytes_that_are_not_text,
    append_an_entry_with_no_chain,
]


@pytest.mark.parametrize("damage", DAMAGE, ids=lambda f: f.__name__)
def test_a_damaged_record_accepts_nothing_and_is_never_added_to(ledger, damage, caplog):
    accept(ledger)
    accept(ledger, region="us")
    damage(ledger.path)
    damaged = ledger.path.read_bytes()

    with caplog.at_level(logging.ERROR, logger=legal_store.__name__):
        # Not for the entry that was touched, and not for one that was not.
        assert ledger.is_accepted(DEVICE, "uk_eu") is False
        assert ledger.is_accepted(DEVICE, "us") is False
    assert ledger.verify() is False
    assert any("not accepted" in record.getMessage() for record in caplog.records)

    with pytest.raises(LedgerError):
        accept(ledger, device="11:22:33:44:55:66")
    assert ledger.path.read_bytes() == damaged


@pytest.mark.parametrize(
    "damage", [append_invalid_json, append_a_list, append_a_number, append_bytes_that_are_not_text]
)
def test_reading_the_entries_of_an_unreadable_record_says_so(ledger, damage):
    """The store does not hand a caller half a record, or a line that is no entry."""
    accept(ledger)
    damage(ledger.path)
    with pytest.raises(ValueError):
        ledger.entries()


def test_an_unreadable_record_is_reported_without_quoting_it(ledger, caplog):
    accept(ledger)
    with ledger.path.open("ab") as fh:
        fh.write(b"\xff\xfesecret-looking-bytes\n")
    with caplog.at_level(logging.ERROR, logger=legal_store.__name__):
        assert ledger.is_accepted(DEVICE, "uk_eu") is False
    [record] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "UnicodeDecodeError" in record.getMessage()
    assert "secret-looking" not in record.getMessage()
    assert "0xff" not in record.getMessage()
    with pytest.raises(LedgerError) as refused:
        accept(ledger)
    assert "UnicodeDecodeError" in str(refused.value)
    assert "secret-looking" not in str(refused.value)
    assert "0xff" not in str(refused.value)


def test_a_record_that_cannot_be_read_accepts_nothing(ledger, monkeypatch):
    accept(ledger)

    def denied(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr("builtins.open", denied)
    assert ledger.is_accepted(DEVICE, "uk_eu") is False
    assert ledger.verify() is False
    with pytest.raises(LedgerError):
        accept(ledger)


def test_a_record_that_cannot_be_written_is_an_error_not_a_silent_success(tmp_path):
    (tmp_path / ACCEPTANCE_LOG_FILENAME).mkdir()  # a directory where the file should be
    ledger = AcceptanceLedger(str(tmp_path))
    with pytest.raises(LedgerError, match="cannot be written"):
        accept(ledger)
    assert ledger.is_accepted(DEVICE, "uk_eu") is False


def test_a_refusal_is_still_the_runtime_error_older_callers_caught(ledger):
    accept(ledger)
    edit_a_field(ledger.path)
    with pytest.raises(RuntimeError):
        accept(ledger)


# -- the audit line -----------------------------------------------------------------


def test_an_acceptance_is_mirrored_into_the_audit_log(tmp_path, ledger):
    entry = accept(ledger)
    append_audit_line(str(tmp_path), entry)
    [line] = (tmp_path / AUDIT_LOG_FILENAME).read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    nothing = dict.fromkeys(("node", "command", "class", "frame", "detail"), "")
    assert record == {
        **nothing,
        "v": 2,
        "id": record["id"],
        "ts": entry["accepted_at"],
        "device": DEVICE,
        "event": "terms_accepted",
        "source": "ha_integration",
        "user": None,
        "region": "uk_eu",
        "terms_version": entry["terms_version"],
        "terms_sha256": entry["terms_sha256"],
        "accepted_by": "Jane Doe",
        "record_hash": entry["record_hash"],
    }


def test_an_audit_log_that_cannot_be_written_is_reported_not_raised(tmp_path, ledger, caplog):
    entry = accept(ledger)
    (tmp_path / AUDIT_LOG_FILENAME).mkdir()
    with caplog.at_level(logging.ERROR, logger=legal_store.__name__):
        append_audit_line(str(tmp_path), entry)
    assert any("audit write failed" in record.getMessage() for record in caplog.records)
