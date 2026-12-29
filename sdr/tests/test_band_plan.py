"""The band plan that comes with the platform, compared with Ofcom's table and its page."""

import json
import re
from pathlib import Path

import pytest

from cookie_jar_sdr.contracts import Reception
from cookie_jar_sdr.plans import BUILT_IN

HERE = Path(__file__).parent
TABLE = json.loads((HERE / "data" / "ofcom_table.json").read_text(encoding="utf-8"))
PAGE = (HERE.parents[1] / "docs" / "sdr" / "BAND_PLANS.md").read_text(encoding="utf-8")
PLAN = BUILT_IN["bp_0000000000000000000000GB01"]
MHZ = 1_000_000

#: What is meant for whoever wants to receive it.
FOR_EVERYBODY = {
    "Aeronautical Radionavigation",
    "Amateur",
    "Broadcasting",
    "Meteorological-Satellite",
    "Radionavigation-Satellite",
    "Standard Frequency and Time Signal",
}
#: Limits that are in no note, and what the page has to name for them.
ELSEWHERE = {27_596_250: "SI 1982/635"}
CITIZENS_BAND = "UK28"


def _hertz(words):
    return round(float(words.replace(",", "")) * MHZ)


def _rows(heading, columns):
    """The rows of the first table under this heading."""
    part = PAGE.split(f"\n## {heading}\n")[1].split("\n## ")[0]
    rows = [line.strip("| \n").split(" |") for line in part.splitlines() if line.startswith("|")]
    rows = [[cell.strip() for cell in row] for row in rows[2:]]
    return [row + [""] * (columns - len(row)) for row in rows]


ROWS = _rows("The lines", 6)
SHARED = [
    tuple(_hertz(end) for end in span.split(" to "))
    for spans, *_ in _rows("Bands that are shared", 3)
    for span in spans.split(", ")
]


def _allocated(entry):
    """What the table has for this band."""
    found = [
        band
        for band in TABLE["bands"]
        if band["low_hz"] < entry.high_hz and band["high_hz"] > entry.low_hz
    ]
    assert found
    return found


def _is_service(wanted, service):
    """Whether what the table allocates includes this. ``Mobile`` alone is every kind."""
    if ("satellite" in wanted.lower()) != ("satellite" in service.lower()):
        return False
    return service.startswith(wanted) or (
        wanted.endswith(" Mobile") and service.startswith("Mobile")
    )


def _numbers(note):
    """Every frequency that a note names in kHz or MHz, whichever it means."""
    words = re.sub("[·∙]", ".", TABLE["notes"][note])
    for found in re.findall(r"\d{1,3}(?: \d{3})+(?!\d)|\d+(?:\.\d+)?", words):
        number = float(found.replace(" ", ""))
        yield round(number * MHZ)
        yield round(number * 1_000)


@pytest.mark.parametrize("entry", PLAN.entries, ids=lambda entry: f"{entry.low_hz}")
def test_a_line_fits_the_table(entry):
    allocated = _allocated(entry)
    note = next(row[5] for row in ROWS if _hertz(row[0].split(" to ")[0]) == entry.low_hz)
    limits = {band[end] for band in TABLE["bands"] for end in ("low_hz", "high_hz")}
    for named in note.split(", "):
        if named in TABLE["notes"]:
            limits.update(_numbers(named))
    for limit in (entry.low_hz, entry.high_hz):
        assert limit in limits or ELSEWHERE[limit] in note, "a limit without a source"
    for service in entry.service.split(", "):
        for band in allocated:
            services = band["primary"] + band["secondary"]
            assert any(_is_service(service, one) for one in services), (service, band)


@pytest.mark.parametrize(
    "entry",
    [entry for entry in PLAN.entries if entry.reception is Reception.GENERAL],
    ids=lambda entry: f"{entry.low_hz}",
)
def test_only_what_is_meant_for_everybody_is_called_that(entry):
    shared = any(low <= entry.low_hz and entry.high_hz <= high for low, high in SHARED)
    if entry.service == "Mobile":
        row = next(row for row in ROWS if _hertz(row[0].split(" to ")[0]) == entry.low_hz)
        assert CITIZENS_BAND in row[5]
        assert shared
        return
    assert entry.service in FOR_EVERYBODY
    private = {
        service
        for band in _allocated(entry)
        for service in band["primary"]
        if service == "Fixed" or ("Mobile" in service and "Satellite" not in service)
    }
    assert shared or not private, private


def test_the_page_has_the_same_lines_as_the_plan():
    def way(entry):
        return f"{entry.mode}, {entry.bandwidth_hz / 1000:g} kHz" if entry.mode else ""

    told = [
        (*(_hertz(end) for end in where.split(" to ")), who, service, reception, how)
        for where, who, service, reception, how, _ in ROWS
    ]
    have = [
        (e.low_hz, e.high_hz, e.name, e.service, str(e.reception), way(e)) for e in PLAN.entries
    ]
    assert told == have


def test_every_shared_band_on_the_page_is_one_of_the_plan():
    limits = {limit for entry in PLAN.entries for limit in (entry.low_hz, entry.high_hz)}
    assert {limit for span in SHARED for limit in span} <= limits


@pytest.mark.parametrize(
    ("frequency_hz", "reception"),
    [
        (909_000, "general"),
        (89_100_000, "general"),
        (145_500_000, "general"),
        (121_500_000, "private"),
        (156_800_000, "private"),
        (392_500_000, "private"),
        (446_006_250, "private"),
        (942_000_000, "private"),
        (433_920_000, "unsettled"),
        (868_300_000, "unsettled"),
        (1_090_000_000, "unsettled"),
    ],
)
def test_what_anybody_knows(frequency_hz, reception):
    [entry] = [e for e in PLAN.entries if e.low_hz <= frequency_hz < e.high_hz]
    assert entry.reception == reception


def test_the_terms_of_the_table_go_with_the_plan():
    terms = (HERE.parent / "cookie_jar_sdr" / "plans" / "OFCOM-TERMS.txt").read_text("utf-8")
    assert " ".join(" ".join(TABLE["terms_of_use"]).split()) in " ".join(terms.split())
    assert TABLE["updated"] == "21st July 2026"
    assert "21 July 2026" in PLAN.source
    assert "21 July 2026" in PAGE
