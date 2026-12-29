"""The tables on the pages say what the code says."""

from __future__ import annotations

import json
import re

import export_sdr_schemas as export
import msgspec
import numpy as np

from cookie_jar_sdr import contracts as c
from cookie_jar_sdr.contracts import SpectrumView
from cookie_jar_sdr.contracts.scanning import REASONS
from cookie_jar_sdr.controller import feeds, streams
from cookie_jar_sdr.dsp.windows import shape
from cookie_jar_sdr.hardware import esp32
from cookie_jar_sdr.interface import OPERATIONS, facts, stream
from cookie_jar_sdr.interface.scans import ScanAction

PAGES = export.TARGET.parent
API = (PAGES / "API_REFERENCE.md").read_text(encoding="utf-8")
SCHEMAS = (PAGES / "DATA_SCHEMAS.md").read_text(encoding="utf-8")
PIPELINE = (PAGES / "DSP_PIPELINE.md").read_text(encoding="utf-8")
SCANNER = (PAGES / "SCANNER_ENGINE.md").read_text(encoding="utf-8")
OPERATING = (PAGES / "OPERATIONS.md").read_text(encoding="utf-8")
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


def test_the_figures_of_the_windows():
    """What a carrier becomes, looked at 64 times as closely as a spectrum does."""
    size, closer = 1024, 64
    expected = []
    for window in c.Window:
        weights, noise_points = shape(window, size)
        turned = np.abs(np.fft.fft(weights.astype(np.float64), size * closer))
        level = 20 * np.log10(np.maximum(turned / turned[0], 1e-9))
        falls = next(n for n in range(1, 6) if level[n * closer] < -80)
        beyond = level[falls * closer : size * closer // 2].max()
        expected.append(
            [
                f"`{window.value}`",
                f"{-level[closer // 2]:.1f} dB",
                f"{noise_points:.1f} points",
                f"{-beyond:.0f} dB below",
                f"{falls} point" + "s" * (falls > 1),
            ]
        )
    assert _table(PIPELINE, "Window") == [expected]


def test_the_choices_of_a_view():
    (rows,) = _table(PIPELINE, "Setting")
    assert [row[0].strip("`") for row in rows] == [
        field.name for field in msgspec.structs.fields(c.SpectrumView)
    ]


def test_the_table_of_the_messages_of_a_stream():
    (rows,) = _table(API, "`type`")
    assert [(row[0].strip("`"), row[1]) for row in rows] == [
        *((name, "you") for name in stream.FROM_PAGE),
        *((name, "platform") for name in stream.TO_PAGE),
    ]


def _words(rows: list[list[str]]) -> list[str]:
    return [word.strip("`") for row in rows for word in row[0].split(", ")]


def test_the_tables_of_the_scanner():
    (modes,), (stays,) = _table(SCANNER, "Mode"), _table(SCANNER, "`resume`")
    (states,), (reasons,) = _table(SCANNER, "State"), _table(SCANNER, "`reason`")
    assert set(_words(modes)) == set(c.ScanMode)
    assert _words(stays) == list(c.Resume)
    assert _words(states) == [
        *("idle", "loading_profile", "acquiring_receiver", "tuning", "settling", "measuring"),
        *("signal_detected", "holding", "resuming", "completed", "failed"),
    ]
    assert set(_words(states)) == set(c.ScanState)
    assert [(row[0].strip("`"), f"{row[1]}.") for row in reasons] == list(REASONS.items())
    (actions,) = _table(API, "`action`")
    assert _words(actions) == list(ScanAction)


def test_the_limits_of_a_stream():
    (rows,) = _table(API, "What")
    limits = dict(rows)
    most = SpectrumView(size=65_536, frames_per_s=50)
    for name, numbers in {
        "Connections": (streams.MOST_OF_ONE_PERSON, streams.MOST_PAGES),
        "Views on one connection": (streams.MOST_WATCHES,),
        "Different views of one radio": (feeds.MOST_OF_ONE_RADIO, feeds.MOST_VIEWS),
        "Points in a second, from one radio": (
            *(feeds.MOST_POINTS, most.size * most.frames_per_s),
        ),
        "Messages": (streams._FROM_A_PAGE, streams._A_NEW_VIEW),
    }.items():
        said = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", limits[name])]
        assert said == list(numbers), name


def test_the_lists_of_records_and_error_codes():
    (records,) = _table(SCHEMAS, "Schema")
    assert [row[0].strip("`") for row in records] == list(c.RECORDS)
    (codes,) = _table(SCHEMAS, "Code")
    assert {row[0].strip("`"): f"{row[1]}." for row in codes} == c.ERROR_CODES


def test_the_table_of_operations():
    expected = [
        [
            f"`{operation.method} {operation.path}`",
            operation.summary,
            operation.role.value if operation.role else "everyone",
            ", ".join(
                ["password again"] * operation.proof
                + ["no token"] * bool(operation.role and (operation.proof or not operation.token))
            ),
        ]
        for operation in OPERATIONS.values()
    ]
    (rows,) = _table(API, "Request")
    assert [row + [""] * (4 - len(row)) for row in rows] == expected


def test_every_setting_of_the_programs_is_on_the_page():
    package = export.REPO / "sdr" / "cookie_jar_sdr"
    code = "".join(path.read_text(encoding="utf-8") for path in package.rglob("*.py"))
    (rows,) = _table(API, "Setting")
    assert {row[0].strip("`") for row in rows} == set(re.findall(r"\bSDR_[A-Z_]+[A-Z]\b", code))


def test_every_command_of_the_machine_is_on_the_page():
    from cookie_jar_sdr import sdrctl

    (commands,) = (
        action.choices for action in sdrctl._parser()._actions if hasattr(action.choices, "keys")
    )
    (rows,) = _table(API, "Command")
    assert [row[0].strip("`").split()[1] for row in rows] == list(commands)


def test_the_tables_about_operations():
    (reasons,) = _table(OPERATING, "`reason`")
    assert {row[0].strip("`"): f"{row[1]}." for row in reasons} == c.RECORDING_REASONS
    (topics,) = _table(OPERATING, "Topic, after the prefix")
    assert _words(topics) == [facts.STATUS_TOPIC, *facts.FACTS]
    (kept,) = [[row[0] for row in topics if row[2] == "yes"]]
    assert kept == ["`status`", "`state`"]
    (names,) = _table(OPERATING, "Name, after `cookie_jar_sdr_`")
    source = (export.REPO / "sdr/cookie_jar_sdr/controller/metrics.py").read_text("utf-8")
    for name in _words(names):
        # Some of the names are put together from two parts.
        assert name.removesuffix("_total").split("_", 1)[-1] in source, name
    (settings,) = _table(OPERATING, "In `sdr/.env`")
    compose = (export.REPO / "sdr" / "compose.mqtt.yaml").read_text("utf-8")
    assert set(_words(settings)) == set(re.findall(r"\$\{(SDR_MQTT[A-Z_]*)", compose))
