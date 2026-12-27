"""What indexing an upload costs for each record, and that the quick way finds the same.

An upload can hold 100,000 records, so what is done for each of them is what an upload
costs. Time differs between machines and runs. The number of calls does not, so that is
what is held here.
"""

from __future__ import annotations

import json
import random
import re
import sys
import tracemalloc
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

import wardrive_receiver
from wardrive_receiver.database import MAX_NEW_DEVICES, WardriveDatabase
from wardrive_receiver.enrichment import OfflineRegistry, get_default_registry
from wardrive_receiver.fields import Fields, fold, fold_any
from wardrive_receiver.parser import extract_records, parse_upload
from wardrive_receiver.service.archive import ArchiveStore
from wardrive_receiver.service.first_seen import FirstSeenEvents
from wardrive_receiver.service.settings import ConfigError
from wardrive_receiver.service.settings import load as load_config

PACKAGE = str(Path(wardrive_receiver.__file__).parent)
RECORDS = 500

# Calls for each record, made by the receiver's own code: what is inside Python's
# library differs between its versions. Measured on 3.12 and 3.14, and 15% added.
#
# A test that fails here has found more work for each record. If that work is wanted,
# run `pytest receiver/tests/test_ingest_cost.py`, which names the new number, and write
# it here with 15% added, and the reason in the commit.
LIMITS = {"csv": 586, "json": 553, "biscuit_stream": 572}


def _records() -> list[dict[str, Any]]:
    return [
        {
            "MAC": f"00:1B:63:00:{number >> 8:02X}:{number & 255:02X}",
            "SSID": f"Example {number}",
            "AuthMode": "[WPA2-PSK-CCMP][ESS]",
            "FirstSeen": "2026-12-01 10:00:00",
            "Channel": "6",
            "RSSI": "-60",
            "CurrentLatitude": "0.001",
            "CurrentLongitude": "0.002",
            "AltitudeMeters": "3",
            "AccuracyMeters": "4",
            "Type": "WIFI",
        }
        for number in range(RECORDS)
    ]


def _payload(fmt: str) -> bytes:
    records = _records()
    if fmt == "json":
        return json.dumps(records).encode()
    if fmt == "biscuit_stream":
        shown = ("SSID", "MAC", "Channel", "RSSI")
        lines = [f"DATA:AP:{','.join(record[name] for name in shown)},[WPA2]" for record in records]
        return "\n".join(lines).encode()
    lines = [",".join(records[0]), *(",".join(record.values()) for record in records)]
    return "\n".join(lines).encode()


def _calls(work: Callable[[], object]) -> int:
    """How many calls the receiver's own code makes for this."""
    made = 0

    def count(frame, event, _argument) -> None:
        nonlocal made
        if event in ("call", "c_call") and frame.f_code.co_filename.startswith(PACKAGE):
            made += 1

    sys.setprofile(count)
    try:
        work()
    finally:
        sys.setprofile(None)
    return made


@pytest.mark.parametrize("fmt", LIMITS)
def test_a_record_costs_no_more_than_it_did(tmp_path, fmt):
    db = WardriveDatabase(tmp_path / "index.sqlite3")
    db.initialize_sync()
    payload = _payload(fmt)

    def upload(number: int) -> None:
        about = {"submission_id": f"{number:032x}", "format": fmt}
        rows = extract_records(payload, fmt)
        assert db.ingest_upload_sync(payload, about, f"{number}", records=rows) == RECORDS

    upload(1)  # what is remembered from then on
    each = _calls(lambda: upload(2)) / RECORDS
    assert each <= LIMITS[fmt], f"{fmt}: {each:.0f} calls for each record"


def test_a_record_that_waits_to_be_stored_takes_a_quarter_of_a_kilobyte(tmp_path):
    """Beside the thousand that are being worked on. As a tuple it takes 1.6, as text 0.9."""
    db = WardriveDatabase(tmp_path / "index.sqlite3")
    db.initialize_sync()
    head, *rows = _payload("csv").splitlines()

    def most(times: int) -> int:
        payload = b"\n".join([head, *rows * times])
        about = {"submission_id": f"{times:032x}", "format": "csv"}
        tracemalloc.start()
        try:
            records = parse_upload(payload, "text/csv").records
            stored, _ = db.ingest_upload_sync(
                payload, about, f"{times}", records=records, include_new_devices=True
            )
            assert stored == times * RECORDS
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    most(1)  # what is remembered from then on
    assert (most(8) - most(4)) / (4 * RECORDS) < 256


def test_a_few_long_records_are_worked_on_one_after_the_other(tmp_path):
    """One of these is made into a row of a megabyte, and there are not a thousand."""
    db = WardriveDatabase(tmp_path / "index.sqlite3")
    db.initialize_sync()
    row = b",".join([b"\x01" * 7000] * 9)
    payload = b"\n".join([b"SSID,Payload,serviceData,RCOIs,a,b,c,d,e", *[row] * 60])
    about = {"submission_id": f"{1:032x}", "format": "csv"}
    records = parse_upload(payload, "text/csv").records
    tracemalloc.start()
    try:
        assert db.ingest_upload_sync(payload, about, "x", records=records) == 60
        assert tracemalloc.get_traced_memory()[1] < 12 * 1024 * 1024
    finally:
        tracemalloc.stop()


def test_the_index_is_made_anew_with_little_memory(tmp_path):
    """The archive can hold a file from before the limits, whose rows have gigabytes."""
    name = random.Random(1).randbytes(32_000).hex()
    payload = f"{name},MAC\n".encode() + b"1,x\n" * 501
    archive = ArchiveStore(tmp_path / "archive")
    archive.prepare_sync()
    about = {"submission_id": "a" * 32, "format": "csv"}
    archive.write_sync("a" * 32, datetime(2026, 10, 1, tzinfo=UTC), "csv", payload, about)
    db = WardriveDatabase(tmp_path / "index.sqlite3")
    db.initialize_sync()
    tracemalloc.start()
    try:
        assert db.restore_archive_sync(tmp_path / "archive")["indexed"] == 1
        assert tracemalloc.get_traced_memory()[1] < 10 * 1024 * 1024  # of 33 MiB
    finally:
        tracemalloc.stop()
    assert db.get_upload_sync("a" * 32)["record_count"] == 501


@pytest.mark.parametrize(
    "said",
    [",".join(["180a"] * 100_000), ["180a"] * 100_000, "x" * 100_000, ["x" * 100_000]],
)
def test_the_services_of_a_record_are_read_up_to_a_number(said):
    services = json.loads(get_default_registry().lookup_services(said))
    assert 1 <= len(services) <= 64
    assert all(len(service["uuid"]) <= 64 for service in services)


def test_a_long_text_of_services_is_not_taken_apart_whole():
    registry, said = get_default_registry(), "a," * 500_000
    tracemalloc.start()
    try:
        registry.lookup_services(said)
        assert tracemalloc.get_traced_memory()[1] < 1024 * 1024
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("said", ["9" * 5000, "[" * 5000, "[" * 60_000])
def test_a_list_of_services_that_cannot_be_read_is_a_text(said):
    (service,) = json.loads(get_default_registry().lookup_services(said))
    assert service == {"uuid": said[:64], "name": None, "registry": None}


def test_new_devices_are_described_up_to_a_number_and_then_counted(tmp_path):
    db = WardriveDatabase(tmp_path / "index.sqlite3")
    db.initialize_sync()
    rows = [f"02:00:00:00:{n >> 8:02X}:{n & 255:02X},WIFI" for n in range(MAX_NEW_DEVICES + 30)]
    about = {"submission_id": f"{1:032x}", "format": "csv"}
    count, new = db.ingest_upload_sync(
        "\n".join(["MAC,Type", *rows]).encode(), about, "x", include_new_devices=True
    )
    assert (count, len(new), new.more) == (len(rows), MAX_NEW_DEVICES, 30)
    assert [device["mac"] for device in new] == [row[:17] for row in rows[:MAX_NEW_DEVICES]]
    events = FirstSeenEvents(b"k" * 32, max_per_upload=20)
    assert events.add(new, new.more) == 20
    assert events.take()["omitted"] == len(rows) - 20


def test_as_many_new_devices_are_described_as_an_upload_can_make_events_for(tmp_path):
    path = tmp_path / "receiver.toml"
    for most, fits in ((MAX_NEW_DEVICES, True), (MAX_NEW_DEVICES + 1, False)):
        path.write_text(f"[ingest]\nrequire_https = false\n[events]\nmax_per_upload = {most}\n")
        with nullcontext() if fits else pytest.raises(ConfigError):
            assert load_config(path).events.max_per_upload == most


# -- column names ------------------------------------------------------------------

ASKED = ("CurrentLatitude", "gps_lat", "SSID", "name", "X")
spellings = st.sampled_from(ASKED).flatmap(
    lambda name: st.sampled_from(
        [name, name.upper(), name.lower(), f" {name}", "-".join(name), f"{name}_", f"{name}2"]
    )
)
said = st.sampled_from([None, "", "  ", "a", "b", 0, 1.5, False, [], ["c"], {}])


@given(row=st.dictionaries(spellings | st.text(max_size=80), said), asked=st.permutations(ASKED))
def test_a_name_is_found_however_it_is_written(row, asked):
    """Of columns that are one name the last counts, and of names the first that says something."""

    def folded(name: str) -> str:
        return re.sub(r"[^a-z0-9]", "", name.lower())

    expected = None
    for wanted in asked:
        value = None
        for name in row:
            if folded(name) == folded(wanted):
                value = row[name]
        if value is not None and str(value).strip():
            expected = value
            break
    assert Fields(row).pick(*asked) == expected


def test_the_names_that_an_upload_makes_up_are_not_all_remembered():
    fold.cache_clear()
    for number in range(3000):
        assert fold_any(f"Column {number}") == f"column{number}"
        assert fold_any(f"{number} " + "X" * 1000) == f"{number}" + "x" * 1000
    kept = fold.cache_info()
    assert kept.currsize == kept.maxsize == 1024 and kept.misses == 3000


# -- vendor prefixes ---------------------------------------------------------------


def _prefixes(count: int, seed: int) -> dict[str, dict[str, str]]:
    """A list of prefixes as they come: 6, 7 or 9 digits, or filled up to a whole address."""
    chosen, found = random.Random(seed), {}
    while len(found) < count:
        digits = chosen.choice((6, 7, 9, 12))
        # Few beginnings, so that many of them lie in one another or say the same.
        begins = f"0{chosen.choice('048C')}{chosen.choice('01')}"
        begins += "".join(chosen.choice("0F") for _ in range(3))
        prefix = begins + "".join(chosen.choice("0123456789ABCDEF") for _ in range(digits - 6))
        bits = chosen.choice([b for b in (24, 25, 28, 30, 36) if b <= digits * 4])
        about = {"vendor": f"{prefix}/{bits}", "registry": "Test", "updated_at": ""}
        found[prefix] = {**about, "bits": str(bits)}
    return found


def _search(oui: dict[str, dict[str, str]], address: str) -> tuple[str, str] | None:
    """The rule, read from the list itself: the most bits win, then the longest prefix."""
    for prefix, data in sorted(
        oui.items(), key=lambda item: (int(item[1]["bits"]), len(item[0])), reverse=True
    ):
        digits = (int(data["bits"]) + 3) // 4
        decides = prefix[:digits] if len(prefix) == 12 else prefix
        if decides == address[:digits]:
            return data["vendor"], decides
    return None


def test_a_vendor_is_the_one_that_the_list_names():
    chosen = random.Random(1)
    oui = _prefixes(400, seed=2)
    registry = OfflineRegistry(oui, {}, {})
    named = 0
    for _ in range(5000):
        begins = chosen.choice(list(oui))[: chosen.choice((3, 5, 6, 7, 9, 12))]
        address = (begins + "".join(chosen.choice("0123456789ABCDEF") for _ in range(12)))[:12]
        found = registry.lookup_vendor(address)
        expected = _search(oui, address) or (None, None)
        assert (found["vendor_name"], found["vendor_prefix"]) == expected, address
        named += expected[0] is not None
    assert 1000 < named < 4500


def _instructions(work: Callable[[], object]) -> int:
    """How many instructions the interpreter carries out in the receiver's own code.

    A loop over a list needs no call, so counting those would not show it.
    """
    made, monitoring, tool = 0, sys.monitoring, 4  # coverage and profilers have others

    def count(code, _offset) -> object:
        nonlocal made
        if not code.co_filename.startswith(PACKAGE):
            return monitoring.DISABLE
        made += 1
        return None

    monitoring.use_tool_id(tool, "test_ingest_cost")
    try:
        monitoring.register_callback(tool, monitoring.events.INSTRUCTION, count)
        monitoring.set_events(tool, monitoring.events.INSTRUCTION)
        work()
    finally:
        monitoring.set_events(tool, 0)
        monitoring.register_callback(tool, monitoring.events.INSTRUCTION, None)
        monitoring.free_tool_id(tool)
    return made


def test_a_longer_list_costs_a_record_nothing_more():
    registries = [OfflineRegistry(_prefixes(n, seed=n), {}, {}) for n in (100, 39_000)]
    unknown = "F4:00:00:00:00:01"
    # Also what the interpreter and the registry do at the first time only.
    assert {registry.lookup_vendor(unknown)["vendor_name"] for registry in registries} == {None}
    few, many = (_instructions(partial(registry.lookup_vendor, unknown)) for registry in registries)
    assert few > 0
    assert many <= few * 1.2
