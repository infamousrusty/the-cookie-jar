"""The lines of a Biscuit, as the receiver reads them in a recording.

``tests/fixtures/device_lines.v1.json`` is one table for everything that reads such lines.
The bridge's half is ``bridge/tests/test_device_lines.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from wardrive_receiver.database import normalise_record
from wardrive_receiver.parser import (
    MAX_LINE_BYTES,
    SKIPPED_LINES,
    PayloadError,
    detect_format,
    extract_records,
    parse_upload,
)

TABLE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "device_lines.v1.json"
LINES = json.loads(TABLE.read_text(encoding="utf-8"))["lines"]
RADIOS = {"ap": "WIFI", "bt": "BLE", "flock": "UNKNOWN", "flock_mark": "WIFI", "meta": "BLE"}
RADIOS_OF_TYPES = {"CLASSIC": "BLUETOOTH"}
CATEGORIES = {"flock": "FLOCK", "flock_mark": "FLOCK_SIGNATURE", "meta": "META_SMART_GLASSES"}


def _reads(entry):
    return None if entry.get("not_in") == "receiver" else entry.get("in_receiver", entry["reads"])


def _is_kept(entry):
    return _reads(entry) is not None


KEPT = [entry for entry in LINES if _is_kept(entry)]
NOT_KEPT = [entry for entry in LINES if not _is_kept(entry)]


@pytest.mark.parametrize("entry", KEPT, ids=lambda entry: entry["name"])
def test_the_index_holds_what_the_table_says(entry):
    (record,) = parse_upload(entry["line"].encode(), "text/plain").records
    row = normalise_record(record, "u" * 32, 1)
    reads = _reads(entry)
    assert row["mac"].upper() == reads["address"]
    assert (row["ssid"] or "") == reads["name"]
    assert row["rssi"] == reads["rssi"]
    assert row["channel"] == reads.get("channel")
    assert row["auth_mode"] == reads.get("security")
    assert row["node_mac"] == reads.get("node")
    assert row["sf_flags"] == reads.get("hint")
    assert row["manufacturer_data"] == reads.get("payload")
    assert (row["method"] or row["signature_code"]) == reads.get("detail")
    kind = reads["kind"]
    heard_on = entry["line"].rpartition(",")[2]
    if kind != "flock":
        assert row["radio_type"] == RADIOS_OF_TYPES.get(reads.get("type"), RADIOS[kind])
    elif heard_on in {"BLE", "WIFI"}:
        assert row["radio_type"] == heard_on
    if "type" in reads:
        assert record["Type"] == reads["type"]
    if kind in CATEGORIES:
        assert row["detection_category"] == CATEGORIES[kind]


def test_the_kind_of_a_line_may_be_in_small_letters():
    line = b"DATA:ap:Home,02:00:00:00:00:01,6,-50,WPA2"
    (record,) = parse_upload(line, "text/plain").records
    row = normalise_record(record, "u" * 32, 1)
    assert (row["record_type"], row["source_collection"]) == ("DATA:AP", "wifi")


@pytest.mark.parametrize("entry", NOT_KEPT, ids=lambda entry: entry["name"])
def test_a_line_without_an_observation_takes_nothing_from_the_others(entry):
    before, after = (kept["line"] for kept in KEPT[:2])
    alone = parse_upload(f"{before}\n{after}\n".encode(), "text/plain")
    recording = parse_upload(f"{before}\n{entry['line']}\n{after}\n".encode(), "text/plain")
    assert recording.format == "biscuit_stream"
    assert recording.count == alone.count == 2
    assert recording.source_metadata == {SKIPPED_LINES: 1}
    assert alone.source_metadata == {}
    unnumbered = [
        [{k: v for k, v in record.items() if k != "_source_row_number"} for record in upload]
        for upload in (alone.records, recording.records)
    ]
    assert unnumbered[0] == unnumbered[1]
    assert [record["_source_row_number"] for record in recording.records] == [1, 3]


@pytest.mark.parametrize(
    "entry",
    [  # any other line is, on its own, no recording but some text or a document
        entry
        for entry in NOT_KEPT
        if entry["line"].startswith(("DATA:", "RSP:", "STATUS:", "ERROR:", "TIME:"))
    ],
    ids=lambda entry: entry["name"],
)
def test_a_recording_of_nothing_else_is_refused(entry):
    with pytest.raises(PayloadError) as refused:
        parse_upload(entry["line"].encode(), "text/plain")
    # The code says why and repeats nothing of the line.
    assert str(refused.value).replace("_", "").isalpha()


@pytest.mark.parametrize("content_type", [None, "", "text/plain", "text/csv", "application/x-log"])
@pytest.mark.parametrize(
    "first",
    [
        "STATUS:1:Ready",
        "ERROR:Busy, try again",
        "TIME:REQUEST:",
        '{"v":1,"c5Connected":true}',
        "Guru Meditation Error, core 0",
        # A network may be named like the columns of a table.
        "DATA:AP:a,mac,ssid,type,02:00:00:00:00:09,6,-50,OPEN",
    ],
)
def test_a_recording_is_known_by_its_records_and_not_by_its_first_line(first, content_type):
    recording = f"\n{first}\r\n{KEPT[0]['line']}\r\nDATA:STATS:0,0,0,0,0,0,0\r\n".encode()
    parsed = parse_upload(recording, content_type)
    assert parsed.format == "biscuit_stream"
    assert parsed.count == (2 if first.startswith("DATA:AP") else 1)
    assert all(record["BSSID"] for record in parsed.records)


@pytest.mark.parametrize("content_type", ["text/plain", "text/csv", "x/y"])
@pytest.mark.parametrize("first", [b"STATUS:1:Ready", b'{"v":1,"c5Connected":true}'])
def test_a_recording_may_begin_with_more_than_its_opening_lines(first, content_type):
    recording = first + b"\n" + b'STATUS:1:Ready\n{"v":1}\n' * 75 + KEPT[0]["line"].encode()
    parsed = parse_upload(recording, content_type)
    assert (parsed.format, parsed.count) == ("biscuit_stream", 1)
    assert parsed.source_metadata == {SKIPPED_LINES: 151}


@pytest.mark.parametrize("content_type", ["text/plain", "text/csv", "application/x-log", None])
@pytest.mark.parametrize("before", [0, 10, 400])
def test_a_name_that_is_no_text_takes_nothing_from_the_others(before, content_type):
    """A network's name is any 32 bytes. The bridge replaces what is no text in one too."""
    good = KEPT[0]["line"].encode() + b"\n"
    names = [b"Caf\xe9", b"Caf\xc3", "\N{GRINNING FACE}".encode()[:3] + b"\xff"]
    odd = b"".join(b"DATA:AP:%b,02:00:00:00:00:02,6,-50,WPA2\n" % name for name in names)
    parsed = parse_upload(good * before + odd + good * 3 + b"DATA:AP:Caf\xc3", content_type)
    assert (parsed.count, parsed.source_metadata) == (before + 6, {SKIPPED_LINES: 1})
    found = [record["SSID"] for record in parsed.records]
    assert found[before : before + 3] == ["Caf\ufffd", "Caf\ufffd", "\ufffd\ufffd"]


@pytest.mark.parametrize("content_type", [None, "text/plain", "text/csv"])
def test_a_table_stays_one_when_a_cell_looks_like_a_record(content_type):
    table = b"SSID,MAC,RSSI\nDATA:AP:x,02:00:00:00:00:01,-50\n"
    assert detect_format(table, content_type) == "csv"
    (record,) = parse_upload(table, content_type).records
    assert record["SSID"] == "DATA:AP:x"
    wigle = b"WigleWifi-1.6,appRelease=1\nSSID,MAC\nDATA:AP:x,02:00:00:00:00:01\n"
    assert detect_format(wigle, content_type) == "csv"


def test_only_the_beginning_of_a_line_says_what_it_is():
    long = b"x" * MAX_LINE_BYTES + KEPT[0]["line"].encode()
    with pytest.raises(PayloadError, match=r"^unable_to_detect_payload_format$"):
        detect_format(long.replace(b",", b" "), "text/plain")
    indented = b" " * (MAX_LINE_BYTES + 9)
    assert detect_format(indented + b'[{"mac": "x"}]', "text/plain") == "json"
    assert detect_format(indented + KEPT[0]["line"].encode(), "text/plain") == "biscuit_stream"


def test_only_the_ends_that_a_file_has_end_a_line():
    """A name can hold what other rules call the end of a line."""
    name = "a\u2028b\x0bc\x1dd\x85e"
    of_another = "\rDATA:BT:,02:00:00:00:00:66,0,B\r!"
    lines = [
        f"DATA:AP:{name}{of_another},02:00:00:00:00:01,6,-50,OPEN",
        "STATUS:1:Ready",
    ]
    for end in ("\n", "\r\n"):
        (record,) = parse_upload(f"{end.join(lines)}{end}".encode(), "text/plain").records
        assert (record["BSSID"], record["SSID"]) == ("02:00:00:00:00:01", name + of_another)
    # The end of a line in files that have no other.
    one = lines[0].replace(of_another, "")
    records = parse_upload("\r".join([one, *lines[1:], one]).encode(), "text/plain").records
    assert [record["SSID"] for record in records] == [name, name]


def test_what_was_kept_before_is_read_again_whatever_is_in_it():
    """The archive is not under what is asked of an upload that arrives."""
    assert extract_records(b"STATUS:1:Ready\nDATA:AP:x,y\n", "biscuit_stream") == []
    assert extract_records(b"a,b\n1,2\n", "csv")[0]["a"] == "1"
    assert extract_records(b"{}", "json") == [{}]
