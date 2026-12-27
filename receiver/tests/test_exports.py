"""The files that observations are exported as, and two of them read again.

What is written comes from the index, so the rows here are made as the index makes them:
from the records of a source (``normalise_record``), with the columns that a release adds.
"""

from __future__ import annotations

import csv
import io
import json
import random
import re
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET  # nosec B405 - parses this test's own output
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from wardrive_receiver import database, exchange, exports, json_text
from wardrive_receiver.cells import read_cell, write_cell
from wardrive_receiver.classification import SHIPPED_RULES, load_rules
from wardrive_receiver.database import WardriveDatabase, normalise_record
from wardrive_receiver.exchange import (
    COLUMNS,
    EVIDENCE,
    SHARE_SAFE,
    STAMP_COLUMNS,
    STAYS_BEHIND,
    Kind,
    Shared,
)
from wardrive_receiver.exports import FORMATS, Stamp, write_export
from wardrive_receiver.models import CanonicalObservation
from wardrive_receiver.parser import PayloadError, parse_upload
from wardrive_receiver.schema import TABLES

WIGLE = Path(__file__).parent / "fixtures" / "wigle-1.6.csv"
KML = "{http://www.opengis.net/kml/2.2}"
IS_IN_BOTH = ("csv", "json")  # what holds every column, and is read again

ADDRESS = "02:00:5E:12:34:56"
RECORD = {
    "MAC": ADDRESS,
    "SSID": "=1+1",
    "AuthMode": "[WPA2]",
    "FirstSeen": "2026-10-12 13:47:21",
    "Channel": 6,
    "Frequency": 2437,
    "RSSI": -58.5,
    "CurrentLatitude": 54.512345,
    "CurrentLongitude": -31.187654,
    "AltitudeMeters": 81.25,
    "AccuracyMeters": 8,
    "Type": "BLE",
    "companyId": "0x0075",
    "serviceUUIDs": ["180f", "0000fd5a-0000-1000-8000-00805f9b34fb"],
}


def _rows(*records, **more):
    return [
        {
            **normalise_record(record, "a" * 32, number),
            **{"id": 40 + number, "review_status": "new", "note": "", "map_excluded": 0},
            **more,
        }
        for number, record in enumerate(records, start=1)
    ]


def _file(rows, fmt, profile=EVIDENCE, decimals=2):
    if profile == EVIDENCE:
        return write_export(exchange.evidence(rows), fmt, Stamp(EVIDENCE))[0]
    return write_export(exchange.share_safe(rows, decimals), fmt, Stamp(SHARE_SAFE, decimals))[0]


def _read_again(body):
    records = parse_upload(body, "application/octet-stream").records
    return [normalise_record(record, "b" * 32, row) for row, record in enumerate(records, 1)]


# Which upload a row came with is new, and so is the record that was sent.
_OF_THE_UPLOAD = {"upload_id", "source_row", "raw_json"}


def _differ(ours, others):
    """What two lists of rows do not agree on."""
    pairs = zip(map(_said, ours), map(_said, others), strict=True)
    return [
        (name, one[name], two[name]) for one, two in pairs for name in one if one[name] != two[name]
    ]


def _said(row):
    return {
        name: row[name] for name in CanonicalObservation.__slots__ if name not in _OF_THE_UPLOAD
    }


def test_every_column_of_the_index_is_in_a_file_or_stays_behind_for_a_reason():
    parts = re.split(r",\s*", TABLES["observations"].strip(" ()\n"))
    of_index = {part.split()[0] for part in parts} - {"UNIQUE(upload_id", "source_row"}
    assert of_index | {"source_row"} == set(COLUMNS) | STAYS_BEHIND


def test_a_file_says_what_it_is():
    rows = _rows(RECORD)
    for profile in (EVIDENCE, SHARE_SAFE):
        stamp = {"format": "cookie-jar-observations", "version": 2, "profile": profile}
        if profile == SHARE_SAFE:
            stamp |= {"coordinate_decimals": 2, "times": "to the hour"}
        document = json.loads(_file(rows, "json", profile))
        assert {**stamp, "observations": document["observations"]} == document
        assert json.loads(_file(rows, "geojson", profile))["cookie_jar"] == stamp
        root = ET.fromstring(_file(rows, "kml", profile))
        data = root.findall(f"{KML}Document/{KML}ExtendedData/{KML}Data")
        assert {part.get("name"): part.findtext(f"{KML}value") for part in data} == {
            name: str(value) for name, value in stamp.items()
        }
        (row,) = csv.DictReader(io.StringIO(_file(rows, "csv", profile).decode("utf-8-sig")))
        assert [*row] == [*COLUMNS, *STAMP_COLUMNS]
        assert (row["export_version"], row["export_profile"]) == ("2", profile)


# -- read again ----------------------------------------------------------------------

_names = st.text(max_size=20) | st.sampled_from(
    ["=1+1", "+44", "-x", "@home", "'=1+1", "''-", "'", "\t=1", "\r\n=1", "\uff1dSUM(1)", " =1",
     'a"b,c', "x;=1;y", 'x;"=1', "a\x00=1;'\x00-2", "REDACTED", "two\nlines", "\x00",
     "\x1f", "NULL", "001"]
)  # fmt: skip
_numbers = st.integers(-(2**70), 2**70) | st.floats() | st.sampled_from(["12", "0x1F", "1F", "-7"])
_addresses = st.from_regex(r"02(:[0-9A-F]{2}){5}", fullmatch=True) | _names
_kinds = st.sampled_from(
    ["WIFI", "BLE", "BT", "GSM", "LTE", "NR", "ZIGBEE", "sub-ghz", "Wi-Fi_6E", "AirTag", "drone",
     "DATA:BT", "DATA:FLOCK", "UNKNOWN", ""]
) | _names  # fmt: skip
_offsets = st.integers(-86399, 86399).map(lambda least: timezone(timedelta(seconds=least)))
_records = st.fixed_dictionaries(
    {},
    optional={
        **dict.fromkeys(["MAC", "NodeMAC"], _addresses),
        **dict.fromkeys(["Type", "radioType", "detectionCategory", "_source_collection"], _kinds),
        **dict.fromkeys(
            ["SSID", "deviceName", "AuthMode", "RCOIs", "manufacturer", "manufacturerData",
             "serviceData", "advertisingData", "addressType", "Serial", "Method", "SignatureCode",
             "signatureProfile", "MCC", "MNC", "LAC", "TAC", "CellID", "eNodeB", "NCI", "band",
             "networkGeneration"],
            _names,
        ),
        **dict.fromkeys(
            ["Channel", "Frequency", "RSSI", "AltitudeMeters", "AccuracyMeters", "RSRP", "RSRQ",
             "SINR", "PCI", "SF", "spamHint", "companyId"],
            _numbers,
        ),
        "CurrentLatitude": st.floats(-91, 91),
        "CurrentLongitude": st.floats(-181, 181),
        "FirstSeen": st.datetimes(datetime(1989, 1, 1), datetime(2100, 1, 1)).map(str)
        | st.datetimes(timezones=_offsets).map(str) | _numbers,
        "serviceUUIDs": st.lists(st.sampled_from(["180f", "fd5a", "1234"]) | _names, max_size=4)
        | _names,
    },
)  # fmt: skip


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
@given(records=st.lists(_records, min_size=1, max_size=4))
@settings(deadline=None, max_examples=300)
def test_a_file_that_is_read_again_gives_the_same_rows(fmt, records):
    rows = _rows(*records)
    # Also where nobody is named and no place: the receiver that wrote it had taken them.
    assert _differ(_read_again(_file(rows, fmt)), rows) == []


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
def test_what_a_record_was_taken_for_stands_without_the_rule_that_said_so(fmt):
    rules = [
        {
            "id": "own-rule",
            "category": "TEA_ROOM",
            "confidence": 0.7,
            "match": [{"field": "onlyInTheSource", "operator": "present"}],
        }
    ]
    row = normalise_record({**RECORD, "onlyInTheSource": 1}, "a" * 32, 1, rules=rules)
    assert row["classification_rule_id"] == "own-rule"
    assert _differ(_read_again(_file([row], fmt)), [row]) == []


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
def test_a_row_as_long_as_any_can_be_is_read_again(fmt):
    names = (
        "SSID AuthMode RCOIs manufacturer manufacturerData Serial serviceData advertisingData "
        "addressType Method SignatureCode signatureProfile _source_collection Type band"
    )
    record = dict.fromkeys(names.split(), '"' * 10_000)
    # What JSON has to write out takes six characters for one.
    record["serviceUUIDs"] = [f"{number:02}" + "\x01" * 80 for number in range(64)]
    rows = _rows(
        record, note='"' * 2000, classification_evidence=json_text.write(["\x01" * 200] * 20)
    )
    body = _file(rows, fmt)
    assert _differ(_read_again(body), rows) == []
    if fmt == "csv":
        longest = max(map(len, body.decode("utf-8-sig").splitlines()))
        assert 65_536 < longest < exchange.LONGEST_ROW / 2


def test_a_cell_is_guarded_and_comes_back():
    for text in (
        "=1",
        "+1",
        "-1",
        "@a",
        "\t1",
        "\r1",
        "\n1",
        "\uff1d1",
        "'=1",
        "''@",
        '"=1',
        "\x00=1",
        " =1",  # a spreadsheet can be told to remove spaces
        " ' =1",
    ):
        assert exchange.guarded(text) == "'" + text and exchange.can_be_run(text)
        assert exchange.unguarded("'" + text) == text
    for text in ("a", "'a", "'", "", " a", " ", "1-1", "a; b", "a;b=1", 5, None):
        assert exchange.guarded(text) == text and not exchange.can_be_run(text)
        assert exchange.unguarded(text) == text


@pytest.mark.parametrize("separator", list(";\t\r\n"))
def test_no_part_of_a_cell_is_run_where_something_else_separates_them(separator):
    # LibreOffice can split at each of these, and Excel does at a semicolon in many countries.
    for start in ("", '"', '""', "\x00", "'", "''", " "):
        text = f"x{separator}{start}=1+1{separator}y"
        assert exchange.guarded(text) == f"x{separator}'{start}=1+1{separator}y"
        assert exchange.unguarded(exchange.guarded(text)) == text


def test_a_table_is_one_that_a_spreadsheet_opens():
    body = _file(_rows({**RECORD, "SSID": "Größe"}, RECORD), "csv")
    assert body.startswith(b"\xef\xbb\xbf") and "Größe".encode() in body  # it is UTF-8
    assert body.count(b"\r\n") == body.count(b"\n") == 3


def test_a_version_that_is_not_known_is_refused():
    rows = _rows(RECORD)
    table, document = _file(rows, "csv"), _file(rows, "json")
    for stamp in (b"3,evidence", b"2,other", b",evidence"):
        with pytest.raises(PayloadError, match="unsupported_export_version"):
            parse_upload(table.replace(b"2,evidence", stamp), "text/csv")
    for change in ({"version": 3}, {"version": True}, {"version": None}, {"profile": "other"}):
        said = {**json.loads(document), **change}
        with pytest.raises(PayloadError, match="unsupported_export_version"):
            parse_upload(json.dumps(said).encode(), "application/json")
    # A row that was cut off says no version, and what it says could be in the wrong column.
    with pytest.raises(PayloadError, match="invalid_csv"):
        parse_upload(table.rstrip(b"\r\n").removesuffix(b",2,evidence"), "text/csv")
    for observations in (None, {}, [1]):
        said = {**json.loads(document), "observations": observations}
        with pytest.raises(PayloadError, match="invalid_json"):
            parse_upload(json.dumps(said).encode(), "application/json")
        # A later version may have it so. Then the file is in order, and the app is old.
        with pytest.raises(PayloadError, match="unsupported_export_version"):
            parse_upload(json.dumps({**said, "version": 3}).encode(), "application/json")


@pytest.mark.parametrize(
    ("column", "cell"),
    [
        ("timestamp", "12/10/2026 13:47"),
        ("latitude", "54,512345"),
        ("latitude", "54512"),
        ("longitude", "-31187"),
        ("bluetooth_company_id", "75"),
        ("bluetooth_company_id", "100000"),  # it was 01E5
        ("rssi", "-58,5"),
        ("channel", "six"),
        ("pci", "REDACTED"),  # and not hidden, since this is evidence
    ],
)
def test_a_table_that_a_spreadsheet_changed_is_refused_and_not_read_in_part(column, cell):
    (row,) = csv.DictReader(io.StringIO(_file(_rows(RECORD), "csv").decode("utf-8-sig")))
    assert parse_upload(_table([row]), "text/csv").count == 1
    with pytest.raises(PayloadError, match="export_was_changed"):
        parse_upload(_table([{**row, column: cell}]), "text/csv")
    without = {("a column of mine" if name == column else name): row[name] for name in row}
    with pytest.raises(PayloadError, match="export_was_changed"):
        parse_upload(_table([without]), "text/csv")
    document = json.loads(_file(_rows(RECORD), "json"))
    document["observations"][0][column] = cell
    with pytest.raises(PayloadError, match="export_was_changed"):
        parse_upload(json.dumps(document).encode(), "application/json")


def test_a_table_can_come_back_with_its_columns_in_another_order_and_some_more():
    (row,) = csv.DictReader(io.StringIO(_file(_rows(RECORD), "csv").decode("utf-8-sig")))
    less = {name: row[name] for name in [*row][::-1] if name not in ("id", "note", "vendor_name")}
    (again,) = _read_again(_table([{"mine": "x", **less}]))
    assert _differ([again], _rows(RECORD)) == []


def _table(rows):
    text = io.StringIO(newline="")
    table = csv.DictWriter(text, [*rows[0]])
    table.writeheader()
    table.writerows(rows)
    return text.getvalue().encode()


def test_a_number_keeps_its_point_where_one_separates_the_thousands():
    numbers = {
        **dict.fromkeys(("latitude", "altitude"), 54.512),
        **{"longitude": -31.187, "rssi": -58.125, "accuracy": 8.0, "channel": 6},
    }
    rows = _rows(RECORD, **numbers)
    (row,) = csv.DictReader(io.StringIO(_file(rows, "csv").decode("utf-8-sig")))
    written = {name: row[name] for name in numbers}
    assert written == {
        **dict.fromkeys(("latitude", "altitude"), "54.5120"),
        **{"longitude": "-31.1870", "rssi": "-58.1250", "accuracy": "8.0", "channel": "6"},
    }
    assert _differ(_read_again(_file(rows, "csv")), rows) == []


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
@pytest.mark.parametrize("profile", [EVIDENCE, SHARE_SAFE])
def test_what_an_earlier_release_stored_without_a_limit_is_in_no_file(fmt, profile):
    # All the bytes of a manufacturer as the number of a company, and services without end.
    bytes_of_a_maker = "4C0012190002005E0053EE"
    services = [{"uuid": "180F", "name": "Battery Service"}] * 2000
    rows = _rows(
        RECORD,
        bluetooth_company_id=bytes_of_a_maker,
        service_uuid_names=json.dumps(services),
    )
    body = _file(rows, fmt, profile)
    assert bytes_of_a_maker.encode() not in body
    (again,) = _read_again(body)
    assert again["bluetooth_company_id"] is None
    assert len(json.loads(again["service_uuid_names"])) == 64
    kept = _file(_rows(RECORD), fmt, profile)
    assert _read_again(kept)[0]["bluetooth_company_id"] == "0075"


def test_a_time_that_is_none_is_in_no_file():
    # Earlier releases stored any text as one. The file could not be read again with it.
    rows = _rows(RECORD, timestamp="about noon")
    assert "timestamp" not in json.loads(_file(rows, "json"))["observations"][0]
    assert _read_again(_file(rows, "csv"))[0]["timestamp"] is None


def _nested(levels):
    return "[" * levels + "]" * levels


# Any text that a file of this form can have where this project writes JSON.
@pytest.mark.parametrize(
    "said",
    [
        _nested(9000),
        '["' + _nested(9000) + '"]',
        "[" + "{}," * 200_000 + "{}]",
        '["\\ud800"]',
        "[1, {}, [[]]]",
        "{",
        "[" * 5,
    ],
    ids=["deep", "deep in a text", "wide", "half a character", "no reasons", "cut", "open"],
)
def test_what_stands_as_text_in_a_file_is_read_within_limits(said):
    """In a process of its own, with threads as small as those of the app's image."""
    columns = ("classification_evidence", "service_uuid_names", "address_flags")
    record = {**json.loads(_file(_rows(RECORD), "json"))["observations"][0]}
    record |= dict.fromkeys(columns, said)
    files = [
        json.dumps(
            {
                "format": exchange.FORMAT,
                "version": 2,
                "profile": SHARE_SAFE,
                "observations": [record],
            }
        ),
        json.dumps([{"_source_format": exchange.FORMAT, **record}]),
        json.dumps([{"MAC": ADDRESS, "serviceUUIDs": said}]),
    ]
    code = textwrap.dedent("""
        import json, sys, threading
        from wardrive_receiver.database import normalise_record
        from wardrive_receiver.parser import parse_upload

        def read():
            for file in json.load(sys.stdin):
                (record,) = parse_upload(file.encode(), "application/json").records
                row = normalise_record(record, "a" * 32, 1)
                json.dumps(row, ensure_ascii=False).encode("utf-8")
                assert len(json.dumps(row)) < 1_000_000 + 2 * len(file)
                print(row["mac"])

        threading.stack_size(1 << 20)
        thread = threading.Thread(target=read)
        thread.start()
        thread.join()
    """)
    done = subprocess.run(
        [sys.executable, "-c", code],
        input=json.dumps(files),
        cwd=Path(exchange.__file__).parents[1],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (done.returncode, done.stdout.split()) == (0, [ADDRESS] * 3), done.stderr[-2000:]


def test_text_that_is_json_is_read_as_deep_and_as_long_as_it_is_written_here():
    longest = json.dumps(["x" * (json_text.LONGEST - 4)])
    assert len(longest) == json_text.LONGEST and json_text.read(longest) is not None
    assert json_text.read(longest + " ") is None
    assert json_text.read("[[[[]]]]") == [[[[]]]] and json_text.read("[[[[[]]]]]") is None
    assert json_text.read('["[[[[["]') == ["[[[[["]
    assert json_text.write(["\ud800", "é"]) == '["\ufffd","é"]'


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
def test_services_come_back_also_where_the_list_of_their_numbers_was_cut(fmt):
    uuids = [f"0000{number:04x}-0000-1000-8000-00805f9b34fb" for number in range(0x1800, 0x1840)]
    rows = _rows({**RECORD, "serviceUUIDs": uuids})
    assert len(rows[0]["service_uuids"]) == 2000  # and is no list any more
    (again,) = _read_again(_file(rows, fmt))
    assert again["service_uuid_names"] == rows[0]["service_uuid_names"]
    assert len(json.loads(again["service_uuid_names"])) == 64


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
def test_a_label_as_long_as_one_can_be_stays_what_it_is(fmt):
    label = "ELECTRONIC_SHELF_LABELS_IN_SUPERMARKETS_"
    rows = _rows(RECORD, detection_category=label, technology=label, radio_type=label)
    (again,) = _read_again(_file(rows, fmt))
    assert len(label) == 40 and again["detection_category"] == again["radio_type"] == label


def test_an_address_has_one_form_however_it_was_written():
    for text in ("02:00:5e:AB:34:56", "02-00-5e-AB-34-56", "02005eAB3456", "0200.5eAB.3456"):
        (row,) = _rows({"MAC": text, "NodeMAC": text, "Type": "WIFI"})
        assert row["mac"] == row["node_mac"] == "02:00:5e:AB:34:56"
        assert _differ(_read_again(_file([row], "csv")), [row]) == []
    # The key of a cell stands where an address does, and what is neither stays.
    for text, kind in (("001010703178", "LTE"), ("02:00-5E:12:34:56", "WIFI"), ("0200", "BLE")):
        (row,) = _rows({"MAC": text, "Type": kind})
        assert row["mac"] == text
        assert _differ(_read_again(_file([row], "json")), [row]) == []


def test_a_table_from_before_there_was_a_version_is_read_as_any_other():
    names = [name for name in COLUMNS if name != "classification_evidence"][:40]
    text = io.StringIO(newline="")
    table = csv.DictWriter(text, names, extrasaction="ignore", lineterminator="\r\n")
    table.writeheader()
    table.writerows(_rows({**RECORD, "SSID": "Tea Room"}))
    parsed = parse_upload(text.getvalue().encode("utf-8-sig"), "text/csv")
    assert parsed.source_metadata == {}
    (row,) = (normalise_record(record, "b" * 32, 1) for record in parsed.records)
    assert (row["mac"], row["ssid"], row["radio_type"]) == (ADDRESS, "Tea Room", "BLE")


# -- share-safe ----------------------------------------------------------------------


def test_each_column_of_a_share_safe_file_has_the_rule_it_should():
    # Every column that can say who it was is here by name, so that a new one is looked at.
    hidden = {name for name, column in COLUMNS.items() if column.shared is Shared.HIDDEN}
    assert hidden == {
        *("mac", "node_mac", "vendor_prefix", "ssid", "serial", "rcois"),
        *("lac", "tac", "cell_id", "enodeb_id", "nci", "pci"),
        *("manufacturer_id", "manufacturer_data", "service_data", "advertising_data"),
        "service_uuids",
    }
    others = {
        name: column.shared
        for name, column in COLUMNS.items()
        if column.shared not in (Shared.HIDDEN, Shared.AS_IS)
    }
    assert others == {
        "timestamp": Shared.ROUNDED,
        "latitude": Shared.ROUNDED,
        "longitude": Shared.ROUNDED,
        "altitude": Shared.LEFT_OUT,
        **dict.fromkeys(("id", "upload_id", "source_row"), Shared.LEFT_OUT),
        **dict.fromkeys(("note", "review_status", "map_excluded"), Shared.LEFT_OUT),
        "service_uuid_names": Shared.KNOWN,
        **dict.fromkeys(
            ("detection_category", "classification_rule_id", "classification_evidence"),
            Shared.SHIPPED,
        ),
    }


def test_the_readme_has_every_column_with_its_rule():
    said = {
        Shared.AS_IS: "As it is",
        Shared.HIDDEN: "`REDACTED`",
        Shared.LEFT_OUT: "Nothing",
        Shared.ROUNDED: "Rounded",
        Shared.KNOWN: "Those with a name there",
        Shared.SHIPPED: "As it is, by a rule that comes with the receiver. `REDACTED` by any other",
    }
    text = (Path(__file__).parents[1] / "README.md").read_text(encoding="utf-8")
    table = text.split("| Column | What it says | In a share-safe file |\n", 1)[1].split("\n\n")[0]
    rows = [line.strip("| ").split(" | ") for line in table.splitlines()[1:]]
    listed = [(name, rule) for names, _, rule in rows for name in re.findall(r"`(\w+)`", names)]
    assert sorted(name for name, _ in listed) == sorted(COLUMNS)
    assert all(rule.startswith(said[COLUMNS[name].shared]) for name, rule in listed)


_exact = st.integers(10_000, 99_999).filter(lambda digits: digits % 1000 not in (0, 500, 999))


@pytest.mark.parametrize("fmt", ["csv", "json", "kml", "geojson"])
@given(
    tail=st.from_regex(r"[0-9A-F]{6}", fullmatch=True),
    north=_exact,
    west=_exact,
    decimals=st.integers(0, 2),
    kind=st.sampled_from(["BLE", "WIFI", "BT", "LTE", "NR", "FLOCK", "ZIGBEE", "ADSB"]),
    seen=st.datetimes(datetime(2026, 1, 1, 0, 1, 1), datetime(2026, 12, 31)).filter(
        lambda moment: moment.minute and moment.second
    ),
)
@settings(deadline=None, max_examples=100)
def test_a_share_safe_file_has_no_address_no_exact_position_and_no_exact_time(
    fmt, tail, north, west, decimals, kind, seen
):
    digits = f"0200A7{tail}"
    address = ":".join(digits[at : at + 2] for at in range(0, 12, 2))
    name = f"Flat of {digits}"
    latitude, longitude = float(f"54.{north}"), float(f"-31.{west}")
    record = {
        **dict.fromkeys(("MAC", "NodeMAC"), address),
        **dict.fromkeys(("SSID", "Serial", "RCOIs"), name),
        **dict.fromkeys(("manufacturerData", "serviceData", "advertisingData"), digits),
        "manufacturer": {"id": 76, "data": digits, "name": name},
        **dict.fromkeys(("LAC", "TAC", "CellID", "eNodeB", "NCI"), digits),
        "serviceUUIDs": ["180f", f"{name}, 180f", f"00000000-0000-1000-8000-{digits}"],
        "CurrentLatitude": latitude,
        "CurrentLongitude": longitude,
        "AltitudeMeters": 81.25,
        "FirstSeen": seen.replace(microsecond=0).isoformat(sep=" "),
        "Type": kind,
    }
    rows = _rows(record, note=f"{name} at {latitude}")
    text = _file(rows, fmt, SHARE_SAFE, decimals).decode("utf-8").upper()
    plain = re.sub(r"[^0-9A-Z]", "", text)
    assert digits not in plain and address not in text and "FLAT" not in text
    assert str(latitude) not in text and str(abs(longitude)) not in text and "81.25" not in text
    assert f"{seen:%H:%M:%S}" not in text and f"{seen:%Y-%m-%dT%H:00:00}" in text
    found = re.findall(r"\b(?:5[45]|3[12])\.(\d+)", text)
    assert found and all(len(places.rstrip("0")) <= decimals for places in found)


@pytest.mark.parametrize("fmt", ["csv", "json", "kml", "geojson"])
def test_the_order_of_a_share_safe_file_says_nothing_but_what_its_rows_say(fmt):
    heard = [
        {**RECORD, "MAC": f"02:00:5E:12:34:{number:02X}", "RSSI": -(number * 7 % 50)}
        | {"FirstSeen": f"2026-10-12 {13 + number // 30}:{number % 30 + 10}:21"}
        for number in range(60)
    ]
    rows = _rows(*heard)
    file = _file(rows, fmt, SHARE_SAFE)
    random.Random(33).shuffle(rows)
    assert _file(rows, fmt, SHARE_SAFE) == file
    if fmt == "json":  # and so a file that is cut has the newest
        times = [row["timestamp"] for row in json.loads(file)["observations"]]
        assert times == sorted(times, reverse=True) and len(set(times)) == 2


def test_a_share_safe_map_has_places_and_not_the_numbers_of_the_index():
    rows = _rows(RECORD, {**RECORD, "MAC": "02:00:5E:12:34:57"})
    names = [name.text for name in ET.fromstring(_file(rows, "kml", SHARE_SAFE)).iter(f"{KML}name")]
    assert names[1:] == ["Observation 1", "Observation 2"]
    nameless = _rows({**RECORD, "MAC": None, "SSID": None})
    assert b"<name>Observation 41</name>" in _file(nameless, "kml")
    for feature in json.loads(_file(rows, "geojson", SHARE_SAFE))["features"]:
        assert "id" not in feature


def test_a_rounded_position_says_nothing_of_the_side_it_was_on():
    rows = [{"latitude": side * 0.004, "longitude": -side * 0.004} for side in (1, -1)]
    assert repr(exchange.share_safe(rows, 2)) == repr([{"latitude": 0.0, "longitude": 0.0}] * 2)


def test_a_column_without_a_rule_is_not_in_a_share_safe_file():
    (row,) = exchange.share_safe(_rows(RECORD, owner_name="Jo"), 2)
    assert "owner_name" not in row and "lookup_set_id" not in row and "raw_json" not in row
    assert set(row) == set(COLUMNS)


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
def test_what_a_share_safe_file_hides_is_nothing_when_it_is_read_again(fmt):
    rows = _rows({**RECORD, "MCC": "234", "LAC": "1234"})
    (again,) = _read_again(_file(rows, fmt, SHARE_SAFE))
    hidden = [name for name, column in COLUMNS.items() if column.shared is Shared.HIDDEN]
    assert {again[name] for name in hidden} == {None}
    assert "REDACTED" not in {again[name] for name in COLUMNS if name in again}
    assert (again["latitude"], again["longitude"]) == (54.51, -31.19)
    assert (again["timestamp"], again["mcc"]) == ("2026-10-12T13:00:00", "234")


@pytest.mark.parametrize("fmt", IS_IN_BOTH)
def test_what_a_share_safe_file_says_of_the_maker_is_kept_when_it_is_read_again(fmt):
    rows = _rows({**RECORD, "MAC": "00:00:5E:00:53:01"}, RECORD, {**RECORD, "MAC": None})
    rows[0] |= {"vendor_name": "Tea Rooms Ltd", "vendor_registry": "IEEE MA-L"}
    again = {row["vendor_name"]: row for row in _read_again(_file(rows, fmt, SHARE_SAFE))}
    assert again["Tea Rooms Ltd"]["vendor_registry"] == "IEEE MA-L"
    flags = [json.loads(row["address_flags"]) for row in _read_again(_file(rows, fmt, SHARE_SAFE))]
    assert sorted(flag["locally_administered"] for flag in flags) == [False, False, True]
    for row in again.values():
        names = [service["name"] for service in json.loads(row["service_uuid_names"])]
        assert "Battery Service" in names and None not in names
        assert row["vendor_prefix"] is None


@pytest.mark.parametrize("fmt", ["csv", "json", "kml", "geojson"])
def test_what_a_rule_of_ones_own_says_is_not_in_a_share_safe_file(fmt):
    # Such a rule can be about one device, and say whose it is.
    match = [{"field": "MAC", "operator": "equals", "value": ADDRESS}]
    own = {"id": "phone-of-jo", "category": "JOS_PHONE", "confidence": 0.7, "match": match}
    # One that calls itself like a rule of this package is still somebody's own.
    named_alike = {**own, "id": "wifi-ap-ssid"}
    for rule in (own, named_alike):
        row = normalise_record(RECORD, "a" * 32, 1, rules=[rule])
        assert row["detection_category"] == "JOS_PHONE"
        assert b"JOS_PHONE" in _file([row], fmt)
        body = _file([row], fmt, SHARE_SAFE)
        assert not any(said in body for said in (b"JOS_PHONE", b"phone-of-jo", b"MAC:equals"))
        if fmt in IS_IN_BOTH:
            (again,) = _read_again(body)
            assert again["detection_category"] == "BLE_DEVICE"
            assert again["classification_rule_id"] == "builtin.ble-transport"


def test_what_the_rules_that_come_with_the_receiver_say_is_in_a_share_safe_file():
    records = ({**RECORD, "Type": "WIFI", "SSID": "x"}, RECORD, {**RECORD, "Type": "AirTag"})
    rules = load_rules(SHIPPED_RULES)
    rows = [normalise_record(record, "a" * 32, 1, rules=rules) for record in records]
    assert {row["classification_rule_id"] for row in rows} == {
        *("wifi-ap-ssid", "builtin.ble-transport", "builtin.signature-taxonomy")
    }
    for name in ("detection_category", "classification_rule_id", "classification_evidence"):
        said = sorted(row[name] for row in exchange.share_safe(rows, 2))
        assert said == sorted(row[name] for row in rows)


def test_a_service_that_has_no_name_is_not_in_a_share_safe_file():
    (row,) = exchange.share_safe(_rows({**RECORD, "serviceUUIDs": ["180f", "1234", ADDRESS]}), 2)
    assert [service["uuid"] for service in json.loads(row["service_uuid_names"])] == ["180f"]
    # As earlier releases named them: by the digits that were left of a text.
    named = ["jo's kit, 180f", "0201180f-0000-1000-8000-00805f9b34fb", "180F", None]
    stored = json.dumps([{"uuid": uuid, "name": "Battery Service"} for uuid in named])
    (row,) = exchange.share_safe([{"service_uuid_names": stored}], 2)
    assert [service["uuid"] for service in json.loads(row["service_uuid_names"])] == ["180F"]
    for broken in ("no json", "{}", '["180f"]'):
        (row,) = exchange.share_safe([{"service_uuid_names": broken}], 2)
        assert row == {"service_uuid_names": "[]"}


def test_a_time_that_cannot_be_read_is_not_handed_on():
    for stored, shared in (
        ("2026-10-12T13:47:21.123456+00:00", "2026-10-12T13:00:00+00:00"),
        ("2026-10-12T13:47:21", "2026-10-12T13:00:00"),
        ("about 13:47:21", None),
        (None, None),
    ):
        assert exchange.share_safe([{"timestamp": stored}], 2) == [{"timestamp": shared}]


# -- maps ----------------------------------------------------------------------------

# In what order the schema of OGC KML 2.2 (07-147r2, ``ogckml22.xsd``) wants the elements that
# are used here: those of every feature, and at the end those of a document or a placemark.
_ORDER = ["name", "description", "ExtendedData", "Point", "Placemark"]
_WITHIN = {
    "kml": {"Document"},
    "Document": {"name", "description", "ExtendedData", "Placemark"},
    "ExtendedData": {"Data"},
    "Data": {"value"},
    "Placemark": {"name", "description", "Point"},
    "Point": {"coordinates"},
}


def test_the_elements_of_a_kml_file_are_in_the_order_of_its_schema():
    for profile in (EVIDENCE, SHARE_SAFE):
        root = ET.fromstring(_file(_rows(RECORD, {**RECORD, "SSID": "<&>\x07"}), "kml", profile))
        for element in root.iter():
            children = [child.tag.removeprefix(KML) for child in element]
            assert set(children) <= _WITHIN.get(element.tag.removeprefix(KML), set())
            if set(children) <= set(_ORDER):
                assert children == sorted(children, key=_ORDER.index)
        assert len(root.findall(f".//{KML}Placemark")) == 2
        about = root.findtext(f"{KML}Document/{KML}description")
        assert "personal data" in about and (profile == SHARE_SAFE) is ("hidden" in about)
        point = root.findtext(f".//{KML}Point/{KML}coordinates")
        assert point == (
            "-31.18765400,54.51234500,81.25"
            if profile == EVIDENCE
            else "-31.19000000,54.51000000,0.00"
        )


@pytest.mark.parametrize("fmt", ["kml", "geojson", "wigle"])
def test_where_there_was_no_fix_there_was_no_place(fmt):
    good = {**RECORD, "SSID": "Tea Room"}
    nowhere = {**good, "CurrentLatitude": 0, "CurrentLongitude": 0}
    on_the_equator = {**good, "CurrentLatitude": 0}
    assert write_export(_rows(good, nowhere, on_the_equator), fmt, Stamp(EVIDENCE))[1] == 2


def test_a_geojson_file_has_the_members_that_rfc_7946_asks_for():
    rows = _rows(RECORD, {**RECORD, "AltitudeMeters": None})
    document = json.loads(_file([*rows, *_rows({"SSID": "nowhere"})], "geojson"))
    assert document["type"] == "FeatureCollection" and len(document["features"]) == 2
    first, second = document["features"]
    assert first["geometry"] == {"type": "Point", "coordinates": [-31.187654, 54.512345, 81.25]}
    assert second["geometry"] == {"type": "Point", "coordinates": [-31.187654, 54.512345]}
    assert (first["type"], first["id"], second["id"]) == ("Feature", 41, 42)
    assert first["properties"]["ssid"] == "=1+1"  # a string of JSON, which nothing runs
    assert first["properties"]["service_uuid_names"][0]["uuid"] == "180f"
    assert not {"id", "latitude", "longitude", "altitude"} & set(first["properties"])


# -- WiGLE ---------------------------------------------------------------------------


def test_a_wigle_file_is_the_one_that_was_read():
    source = WIGLE.read_bytes()
    rows = [
        normalise_record(record, "a" * 32, number)
        for number, record in enumerate(parse_upload(source, "text/csv").records, 1)
    ]
    body, written = write_export(rows, "wigle", Stamp(EVIDENCE))
    assert body == source and written == len(rows) == 8


@pytest.mark.parametrize(
    "change",
    [
        {"MAC": "02:00:5E:12:34"},
        {"MAC": None},
        {"FirstSeen": None},
        {"CurrentLatitude": None},
        {"Type": "NFC"},
        {"Type": "ZIGBEE"},
        {"Type": "LTE"},  # an address is no key of a cell
        *({"SSID": name} for name in ("=1+1", "+44", "-x", "@home", "\t1", "\uff1d1")),
        *({"SSID": name} for name in ("x;=1+1;y", "x\t=1", "x\n=1", 'x;"=1', "\x00=1")),
        {"AuthMode": "=1+1"},
        {"RCOIs": "=1+1"},
    ],
)
def test_what_has_no_place_in_a_wigle_file_is_left_out(change):
    good = {**RECORD, "SSID": "Tea Room"}
    rows = _rows(good, {**good, **change}, good)
    body, written = write_export(rows, "wigle", Stamp(EVIDENCE))
    assert written == 2 and body.count(b"\n") == 4


def test_a_row_from_an_earlier_index_has_its_place_in_a_wigle_file():
    good = {**RECORD, "SSID": "Tea Room"}
    (row,) = _rows(good)
    for address in ("02-00-5E-12-34-56", "02005E123456"):  # stored as the file had it
        assert _file([{**row, "mac": address}], "wigle") == _file([row], "wigle")
    # A clock that was never set. In a zone that is ahead, that hour has no UTC form.
    for unset in ("0001-01-01T00:00:00+01:00", "0001-01-01T00:00:00", "1970-01-01T00:00:12"):
        rows = [row, {**row, "timestamp": unset}, row]
        assert write_export(rows, "wigle", Stamp(EVIDENCE))[1] == 2


def test_a_cell_is_written_as_the_technology_that_it_was_read_as():
    for name in ("GSM", "WCDMA", "LTE", "NR"):
        said = read_cell(name, "00101_703_17811")
        row = {"radio_type": "CELLULAR", "record_type": "a record of a source", **said}
        assert write_cell(row) == (name, "00101_703_17811")
    for said, name in (
        ("2G", "GSM"),
        ("3G", "WCDMA"),
        ("4G", "LTE"),
        ("5G", "NR"),
        ("UMTS", "WCDMA"),
    ):
        row = {"network_generation": said, "mac": "00101_703_17811"}
        assert write_cell(row) == (name, "00101_703_17811")
    assert write_cell({"record_type": "CDMA", "mac": "1_2_3"}) == ("CDMA", "1_2_3")


def test_a_cell_is_written_with_the_key_that_its_parts_make():
    cell = {"radio_type": "CELLULAR", "mcc": "001", "mnc": "01", "tac": "703", "cell_id": "17811"}
    row = {**cell, "network_generation": "4G", "latitude": 54.5, "longitude": -31.1}
    row["timestamp"] = "2026-10-12T02:01:00+02:00"
    (line,) = _file([row], "wigle").splitlines()[2:]
    assert line == b"00101_703_17811,,,2026-10-12 00:01:00,,,,54.5,-31.1,,,,,LTE"
    for missing in ("mcc", "tac", "cell_id", "network_generation"):
        assert write_export([{**row, missing: None}], "wigle", Stamp(EVIDENCE))[1] == 0
    five = {**row, "network_generation": "5G", "nci": "17811999123"}
    assert b"\n00101_703_17811999123," in _file([five], "wigle")


def test_there_is_no_share_safe_wigle_file():
    with pytest.raises(ValueError, match="unsupported_export_profile"):
        write_export([], "wigle", Stamp(SHARE_SAFE, 2))


# -- how much ------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", FORMATS)
def test_a_file_ends_before_it_is_too_large_and_is_whole(fmt, monkeypatch):
    rows = _rows(*[{**RECORD, "SSID": "Tea Room"}] * 50)
    whole, written = write_export(rows, fmt, Stamp(EVIDENCE))
    assert written == 50
    limit = len(whole) // 2
    monkeypatch.setattr(exports, "MAX_BYTES", limit)
    body, written = write_export(rows, fmt, Stamp(EVIDENCE))
    assert limit * 0.8 < len(body) <= limit and 10 < written < 30
    if fmt == "json":
        assert len(json.loads(body)["observations"]) == written
    elif fmt == "geojson":
        assert len(json.loads(body)["features"]) == written
    elif fmt == "kml":
        assert len(ET.fromstring(body).findall(f".//{KML}Placemark")) == written
    else:
        assert parse_upload(body, "text/csv").count == written


def test_no_more_is_read_for_an_export_than_there_is_memory_for(tmp_path, monkeypatch):
    index = WardriveDatabase(tmp_path / "index.sqlite3")
    index.initialize_sync()
    lines = "".join(f"02:00:00:00:00:{number:02X},{'x' * 100},WIFI\n" for number in range(40))
    about = {
        "submission_id": "a" * 32,
        "received_at": "2026-10-12T00:00:00+00:00",
        "format": "csv",
        "content_type": "text/csv",
        "sha256": "0" * 64,
    }
    index.ingest_upload_sync(f"MAC,SSID,Type\n{lines}".encode(), about, "x")
    monkeypatch.setattr(database, "MAX_EXPORT_TEXT", 10_000)
    found = index.export_observations_sync(limit=1000)
    assert 10 < len(found["items"]) < 40 and found["total"] == 40 and found["truncated"]


def test_a_value_that_json_has_no_word_for_is_left_out():
    rows = [{"mac": ADDRESS, "rssi": float("inf"), "accuracy": float("nan"), "ssid": ""}]
    assert json.loads(_file(rows, "json"))["observations"] == [{"mac": ADDRESS}]


def test_every_kind_of_column_is_used():
    assert {column.kind for column in COLUMNS.values()} == set(Kind)
    assert {column.shared for column in COLUMNS.values()} == set(Shared)
