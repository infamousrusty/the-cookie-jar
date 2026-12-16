"""Tests for the pure-logic legal interlock core (biscuit_bridge.legal)."""

import pathlib

import pytest

from biscuit_bridge import legal
from biscuit_bridge.legal import AcceptanceRecord

REPO = pathlib.Path(__file__).resolve().parents[2]


# -- canonical hashing ------------------------------------------------------


def test_canonical_text_normalises_line_endings_and_trailing_ws():
    a = legal.canonical_text("line one  \r\nline two\r\n")
    b = legal.canonical_text("line one\nline two")
    assert a == b == "line one\nline two\n"


def test_text_sha256_stable_and_sensitive():
    base = legal.text_sha256("hello world\n")
    assert base == legal.text_sha256("hello world")  # trailing newline irrelevant
    assert base != legal.text_sha256("hello  world")  # inner change matters


def test_terms_anchors_match_files_on_disk():
    # Every anchored hash in TERMS must match the canonical text of its file.
    for region, variant in legal.TERMS.items():
        text = (REPO / variant.relpath).read_text(encoding="utf-8")
        assert legal.text_sha256(text) == variant.sha256, region


# -- region normalisation ---------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("uk_eu", "uk_eu"),
        ("US", "us"),
        ("international", "international"),
        ("GB", "uk_eu"),
        ("UK", "uk_eu"),
        ("IE", "uk_eu"),
        ("DE", "uk_eu"),
        ("NO", "uk_eu"),  # EEA
        ("en_GB", "uk_eu"),  # locale
        ("en-US", "us"),
        ("CA", "international"),  # not mapped -> fallback
        ("", "international"),
        (None, "international"),
        ("zz", "international"),
    ],
)
def test_normalise_region(value, expected):
    assert legal.normalise_region(value) == expected


def test_variant_for_unknown_falls_back():
    assert legal.variant_for("atlantis").region == "international"
    assert legal.current_version("uk_eu") == legal.TERMS["uk_eu"].version


# -- acceptance records + hash chain ---------------------------------------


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


def test_chain_builds_and_verifies():
    e1 = legal.chain_entry(_rec(), legal.GENESIS_HASH)
    e2 = legal.chain_entry(_rec(device="node-02"), e1["record_hash"])
    assert e1["prev_hash"] == legal.GENESIS_HASH
    assert e2["prev_hash"] == e1["record_hash"]
    assert legal.verify_chain([e1, e2])
    assert legal.last_hash([e1, e2]) == e2["record_hash"]
    assert legal.last_hash([]) == legal.GENESIS_HASH


def test_chain_detects_field_tamper():
    e1 = legal.chain_entry(_rec(by="Jane"), legal.GENESIS_HASH)
    e2 = legal.chain_entry(_rec(device="node-02"), e1["record_hash"])
    e1["accepted_by"] = "Mallory"  # edit a past record
    assert not legal.verify_chain([e1, e2])


def test_chain_detects_reorder_and_truncation():
    e1 = legal.chain_entry(_rec(), legal.GENESIS_HASH)
    e2 = legal.chain_entry(_rec(device="node-02"), e1["record_hash"])
    e3 = legal.chain_entry(_rec(device="node-03"), e2["record_hash"])
    assert not legal.verify_chain([e2, e1, e3])  # reordered
    assert not legal.verify_chain([e1, e3])  # middle removed


def test_chain_detects_broken_genesis_link():
    e1 = legal.chain_entry(_rec(), "f" * 64)
    assert not legal.verify_chain([e1])


@pytest.mark.parametrize("not_an_entry", [[], "text", 1, None, 1.5, True])
def test_an_entry_that_is_not_an_object_breaks_the_chain(not_an_entry):
    """A ledger is read from a file; "cannot tell" has to mean "not intact"."""
    e1 = legal.chain_entry(_rec(), legal.GENESIS_HASH)
    assert not legal.verify_chain([not_an_entry])
    assert not legal.verify_chain([e1, not_an_entry])
    assert not legal.verify_chain([not_an_entry, e1])


# -- is_accepted ------------------------------------------------------------


def test_is_accepted_matches_current_version_and_hash():
    entries = [legal.chain_entry(_rec(device="node-01", region="uk_eu"), legal.GENESIS_HASH)]
    assert legal.is_accepted(entries, "node-01", "uk_eu")
    assert not legal.is_accepted(entries, "node-02", "uk_eu")  # wrong device
    assert not legal.is_accepted(entries, "node-01", "us")  # wrong region


@pytest.mark.parametrize("stored", ["1", 1.0, 1.9, True, None, [1], "one"])
def test_a_terms_version_that_is_not_stored_as_a_whole_number_never_matches(stored):
    """Compared as stored: no coercion that could raise, or read "1" or 1.9 as 1."""
    assert legal.current_version("uk_eu") == 1
    entry = dict(legal.chain_entry(_rec(region="uk_eu"), legal.GENESIS_HASH), terms_version=stored)
    assert not legal.is_accepted([entry], "node-01", "uk_eu")
    assert not legal.is_accepted([entry], "node-01", "uk_eu", version=1)


def test_an_entry_with_no_terms_version_never_matches():
    entry = legal.chain_entry(_rec(region="uk_eu"), legal.GENESIS_HASH)
    del entry["terms_version"]
    assert not legal.is_accepted([entry], "node-01", "uk_eu")


def test_is_accepted_rejects_wrong_version_and_hash():
    rec = _rec(region="uk_eu")
    e = legal.chain_entry(rec, legal.GENESIS_HASH)
    # tamper the recorded hash -> no longer matches the anchor
    e_bad = dict(e, terms_sha256="0" * 64)
    assert not legal.is_accepted([e_bad], "node-01", "uk_eu")
    # explicit version mismatch
    assert not legal.is_accepted([e], "node-01", "uk_eu", version=999)
    # version override that matches still works regardless of hash when relaxed
    assert legal.is_accepted([e_bad], "node-01", "uk_eu", require_hash_match=False)
