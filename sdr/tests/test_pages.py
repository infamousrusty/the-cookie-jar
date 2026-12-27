"""The tables on the pages say what the code says."""

from __future__ import annotations

import json
import re

import export_sdr_schemas as export

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.hardware import esp32

PAGES = export.TARGET.parent
SCHEMAS = (PAGES / "DATA_SCHEMAS.md").read_text(encoding="utf-8")
HARDWARE = (PAGES / "HARDWARE_SUPPORT.md").read_text(encoding="utf-8")
CELL = re.compile(r"\s*\|\s*")


def _table(text: str, first_column: str) -> list[list[list[str]]]:
    """Every table whose head begins with this word, without its head."""
    tables, rows = [], None
    for line in text.splitlines():
        if not line.startswith("|"):
            rows = None
            continue
        cells = CELL.split(line.strip().strip("|").strip())
        if rows is None and cells[0] == first_column:
            rows = []
            tables.append(rows)
        elif rows is not None and not set(cells[0]) <= {"-"}:
            rows.append(cells)
    return tables


def _sizes(sizes: tuple[int, ...]) -> str:
    return f"{sizes[0]} to {sizes[-1]} points" if len(sizes) > 1 else f"{sizes[0]} points"


def _snapshots(chip: esp32.Chip) -> str:
    usb, serial = chip.snapshots_usb, chip.snapshots_serial
    if usb == serial:
        return _sizes(usb) if usb else "none"
    if not usb:
        return "by serial line only"
    return f"{usb[0]} to {usb[-1]}; by serial line from {serial[0]}"


def test_the_table_of_chips():
    expected = [
        [
            chip.name,
            ", ".join(f"{low} to {high}" for low, high in chip.received),
            f"{chip.longest_burst:,}",
            "yes" if chip.native_usb else "no",
            _sizes(chip.continuous) if chip.continuous else "no",
            _snapshots(chip),
        ]
        for chip in esp32.CHIPS.values()
    ]
    assert _table(HARDWARE, "Chip") == [expected]
    widest = max(chip.widest for chip in esp32.CHIPS.values())
    assert f"up to {widest} MHz, by chip" in HARDWARE


def test_no_radio_is_called_tested_before_it_was():
    rows = _table(HARDWARE, "Date")
    assert len(rows) == 1
    tested = [row for row in rows[0] if row[1] != "none yet"]
    assert bool(tested) != ("No radio has been tested" in HARDWARE)


def test_the_tables_of_the_stream_frame():
    layout = json.loads((export.TARGET / "stream-frame.v1.json").read_text(encoding="utf-8"))
    published = [layout["common"], layout["spectrum"], layout["audio"]]
    pages = _table(SCHEMAS, "Offset")
    assert len(pages) == len(published)
    for page, fields in zip(pages, published, strict=True):
        assert [[row[0], row[1], row[2].strip("`")] for row in page] == [
            [str(field["offset"]), field["type"], field["name"]] for field in fields
        ]


def test_the_flags_and_the_magic_of_the_stream_frame():
    layout = json.loads((export.TARGET / "stream-frame.v1.json").read_text(encoding="utf-8"))
    flags = ", ".join(f"{value} {name}" for name, value in layout["flags"].items())
    assert f"| {flags} |" in SCHEMAS
    assert f"`{layout['magic']}`" in SCHEMAS


def test_the_lists_of_records_and_error_codes():
    (records,) = _table(SCHEMAS, "Schema")
    assert [row[0].strip("`") for row in records] == list(c.RECORDS)
    (codes,) = _table(SCHEMAS, "Code")
    assert {row[0].strip("`"): f"{row[1]}." for row in codes} == c.ERROR_CODES
