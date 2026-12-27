"""The nine kinds of row in a WiGLE export, five of them the cells of mobile networks.

The rows are built as the WiGLE app writes them (``ObservationUploader.java`` and
``NetworkType.java`` in its source, read on 25 December 2026). Every number is made up.
"""

from __future__ import annotations

import pytest

from wardrive_receiver.cells import TECHNOLOGIES
from wardrive_receiver.database import WardriveDatabase, normalise_record
from wardrive_receiver.enrichment import OfflineRegistry
from wardrive_receiver.parser import parse_upload

HEAD = (
    "WigleWifi-1.6,appRelease=2.80,model=x,release=x,device=x,display=x,board=x,brand=x,"
    "star=Sol,body=3,subBody=0\n"
    "MAC,SSID,AuthMode,FirstSeen,Channel,Frequency,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,RCOIs,MfgrId,Type\n"
)
MIDDLE = "2026-10-12 00:01:00,5110,,-77,54.5,-1.1,10,5,,"
CELL = ("mcc", "mnc", "lac", "tac", "cell_id", "nci")
NO_CELL = (None,) * 6
KINDS = {
    # type: its key, the radio, the generation, and the parts of the key
    "WIFI": ("02:00:00:00:00:01", "WIFI", None, NO_CELL),
    "BT": ("02:00:00:00:00:02", "BLUETOOTH", None, NO_CELL),
    "BLE": ("02:00:00:00:00:03", "BLE", None, NO_CELL),
    "NFC": ("02:00:00:00", "NFC", None, NO_CELL),
    "GSM": ("00101_7033_17811", "CELLULAR", "2G", ("001", "01", "7033", None, "17811", None)),
    "CDMA": ("41_12_4711", "CELLULAR", "2G", NO_CELL),
    "WCDMA": (
        *("001001_7033_17811999", "CELLULAR", "3G"),
        ("001", "001", "7033", None, "17811999", None),
    ),
    "LTE": ("001001_703_17811", "CELLULAR", "4G", ("001", "001", None, "703", "17811", None)),
    "NR": (
        *("00101_7033000_17811999123", "CELLULAR", "5G"),
        ("001", "01", None, "7033000", "17811999123", "17811999123"),
    ),
}


def _read(rows):
    return [
        normalise_record(record, "u" * 32, 1) for record in parse_upload(rows, "text/csv").records
    ]


@pytest.mark.parametrize("kind", KINDS)
def test_a_row_of_every_kind_keeps_what_it_says(kind):
    key, radio, generation, cell = KINDS[kind]
    (row,) = _read(f"{HEAD}{key},Name,x;us,{MIDDLE},{kind}\n".encode())
    assert row["mac"] == key and row["ssid"] == "Name"
    assert row["radio_type"] == row["technology"] == radio
    assert row["network_generation"] == generation
    assert tuple(row[column] for column in CELL) == cell


@pytest.mark.parametrize(
    ("kind", "key", "cell"),
    [
        # What a phone says when it does not know an area or a cell.
        ("LTE", "00101_65536_17811", ("001", "01", None, None, "17811", None)),
        ("LTE", "00101_7033_268435456", ("001", "01", None, "7033", None, None)),
        ("GSM", "00101_2147483647_2147483647", ("001", "01", None, None, None, None)),
        ("NR", "00101_16777215_68719476735", None),
        ("NR", "00101_16777216_68719476736", ("001", "01", None, None, None, None)),
        *(("LTE", key, NO_CELL) for key in ("00101_7033", "0010_7033_1", "0010111_7033_1")),
        *(("LTE", key, NO_CELL) for key in ("_7033_1", "null_7033_1", "00101_-1_1", "x", "1__2")),
    ],
)
def test_only_what_a_network_can_send_is_taken_from_a_key(kind, key, cell):
    (row,) = _read(f"{HEAD}{key},Name,x,{MIDDLE},{kind}\n".encode())
    if cell is None:
        cell = ("001", "01", None, "16777215", "68719476735", "68719476735")
    assert row["mac"] == key
    assert tuple(row[column] for column in CELL) == cell


def test_what_a_source_says_itself_counts_before_its_key():
    record = {
        **{"type": "cell", "radio": "LTE", "address": "00101_7033_17811", "mnc": 0},
        **{"mobileCountryCode": "999", "TAC": 5, "eci": "77", "RAT": "LTE Advanced"},
    }
    row = normalise_record(record, "u" * 32, 1)
    assert tuple(row[column] for column in CELL) == ("999", "0", None, "5", "77", None)
    assert row["network_generation"] == "LTE Advanced"
    for field in ("networkType", "technology"):  # and the technology in any of these
        row = normalise_record({"radio": "cellular", field: "nr", "mac": "x"}, "u" * 32, 1)
        assert (row["radio_type"], row["network_generation"]) == ("CELLULAR", "5G")


def test_a_cell_has_no_vendor():
    """Its key can have twelve digits, as an address has."""
    key = "20801_1234_123"
    registry = OfflineRegistry(
        {"208011": {"vendor": "Example", "registry": "x", "bits": "24"}}, {}, {}
    )
    for kind, vendor in (("LTE", None), ("WIFI", "Example")):
        row = normalise_record({"mac": key, "type": kind}, "u" * 32, 1, registry)
        assert row["vendor_name"] == vendor


def test_the_cells_of_an_upload_can_be_read_from_the_index(tmp_path):
    payload = (
        HEAD + "".join(f"{key},Name,x;us,{MIDDLE},{kind}\n" for kind, (key, *_) in KINDS.items())
    ).encode()
    db = WardriveDatabase(tmp_path / "wardrive.sqlite")
    db.initialize_sync()
    assert db.ingest_upload_sync(payload, {"submission_id": "a" * 32, "format": "csv"}, "x") == 9
    cells = db.list_observations_sync(radio_type="CELLULAR")
    assert cells["total"] == 5
    assert {(item["network_generation"], item["mnc"]) for item in cells["items"]} == {
        ("2G", "01"),
        ("2G", None),
        ("3G", "001"),
        ("4G", "001"),
        ("5G", "01"),
    }


def test_every_technology_is_known_as_a_radio():
    assert {*KINDS, "UMTS", "5G"} >= TECHNOLOGIES.keys()
    for name in TECHNOLOGIES:
        assert normalise_record({"type": name}, "u" * 32, 1)["radio_type"] == "CELLULAR"


@pytest.mark.parametrize(("name", "kind"), [("UMTS", "WCDMA"), ("5G", "NR")])
def test_a_technology_goes_by_more_than_one_name(name, kind):
    key, _, generation, cell = KINDS[kind]
    row = normalise_record({"type": name, "mac": key}, "u" * 32, 1)
    assert row["network_generation"] == generation
    assert tuple(row[column] for column in CELL) == cell
