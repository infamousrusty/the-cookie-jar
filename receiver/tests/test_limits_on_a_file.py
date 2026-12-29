"""What one upload may ask of the receiver, and that a good one is read as it always was.

A file of a few kilobytes can ask for hundreds of megabytes once it is taken apart, so
the size of the body alone says little. The limits are in ``parser.py``.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import tracemalloc

import pytest

pytest.importorskip("aiohttp")
from hypothesis import given
from hypothesis import strategies as st
from service_helpers import bearer, make_config, run, with_ingest

from wardrive_receiver import parser
from wardrive_receiver.parser import (
    ARCHIVE_LIMITS,
    DEFAULT_LIMITS,
    ParserLimits,
    PayloadError,
    extract_records,
    iter_records,
    parse_upload,
)
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service.ingest import INGEST_PATH

TYPES = {"csv": "text/csv", "json": "application/json", "biscuit_stream": "text/plain"}
FRAME = "DATA:AP:MyNet,02:00:00:00:00:01,36,-40,[WPA2-PSK]\n"


def _columns(count: int) -> list[str]:
    return ["MAC", *(f"Column{n}" for n in range(1, count))]


def _table(columns: int, rows: int) -> bytes:
    lines = [",".join(_columns(columns))]
    return "\n".join(lines + [",".join("x" * columns)] * rows).encode()


def _objects(columns: int, rows: int) -> bytes:
    return json.dumps([dict.fromkeys(_columns(columns), 1)] * rows).encode()


# -- each limit, at it and one above -------------------------------------------------

AT_MOST = [
    # what is wrong, the limit, its form, the most that passes, and the least that does not
    ("too_many_records", {"max_records": 3}, "csv", _table(2, 3), _table(2, 4)),
    ("too_many_records", {"max_records": 3}, "json", _objects(2, 3), _objects(2, 4)),
    (
        "too_many_records",
        {"max_records": 3},
        "biscuit_stream",
        FRAME.encode() * 3,
        FRAME.encode() * 4,
    ),
    ("too_many_columns", {"max_columns": 5}, "csv", _table(5, 2), _table(6, 2)),
    ("too_many_columns", {"max_columns": 5}, "csv", b"a,mac\n1,2,3,4,5", b"a,mac\n1,2,3,4,5,6"),
    ("too_many_columns", {"max_columns": 5}, "json", _objects(5, 2), _objects(6, 2)),
    # The names of the columns are cells too.
    ("too_many_cells", {"max_cells": 12}, "csv", _table(3, 3), _table(3, 4)),
    # A row that ends early is kept with all the names, too.
    ("too_many_cells", {"max_cells": 9}, "csv", b"a,b,mac\n1\n1", b"a,b,mac\n1\n1\n1"),
    # One list is two, three objects are twelve, and there are five commas.
    ("too_many_cells", {"max_cells": 19}, "json", _objects(2, 3), _objects(3, 3)),
    ("too_many_cells", {"max_cells": 8}, "json", b'[{"mac": []}]', b'[{"mac": [1, 2]}]'),
    ("too_many_cells", {"max_cells": 11}, "json", b'[{"mac": {}},1]', b'[{"mac": {}},1,2]'),
    # Any object, not only a record.
    (
        "too_many_columns",
        {"max_columns": 2},
        "json",
        b'[{"mac": [{"b": 1, "c": 2}, {"d": 3}], "e": [1, 2, 3]}]',
        b'[{"mac": [{"b": 1, "c": 2, "d": 3}]}]',
    ),
    # Four characters of names, three times.
    (
        "column_names_too_long",
        {"max_repeated_names": 12},
        "csv",
        b"a,mac\n1,2\n1\n1,2",
        b"a,mac\n1,2\n1\n1,2\n1,2",
    ),
    (
        "csv_record_too_long",
        {"max_line_bytes": 20},
        "csv",
        b"a,mac\n" + b"x" * 17 + b",1\n1,2",
        b"a,mac\n" + b"x" * 18 + b",1\n1,2",
    ),
    # Each line of a recording counts, and one without an observation is not refused.
    (
        "too_many_lines",
        {"max_lines": 4},
        "biscuit_stream",
        FRAME.encode() + b"\nERROR:x\nx",
        FRAME.encode() + b"\nERROR:x\n\nx",
    ),
    # A record on many short lines is still one record.
    (
        "csv_record_too_long",
        {"max_line_bytes": 20},
        "csv",
        b'a,mac\n"' + b"x\n" * 7 + b'",12\n1,2',
        b'a,mac\n"' + b"x\n" * 7 + b'",123\n1,2',
    ),
    (
        "json_nesting_too_deep",
        {"max_json_depth": 4},
        "json",
        b'[{"mac": [[1]]}]',
        b'[{"mac": [[[1]]]}]',
    ),
]


@pytest.mark.parametrize(
    ("error", "limit", "fmt", "good", "bad"),
    AT_MOST,
    ids=[f"{number}-{case[0]}-{case[2]}" for number, case in enumerate(AT_MOST)],
)
def test_a_limit_holds_at_its_number(error, limit, fmt, good, bad):
    limits = ParserLimits(**limit)
    assert parse_upload(good, TYPES[fmt], limits).count
    for read in (
        lambda: parse_upload(bad, TYPES[fmt], limits),
        lambda: extract_records(bad, fmt, limits),
    ):
        with pytest.raises(PayloadError) as refused:
            read()
        assert refused.value.args == (error,)
    # It is this limit that says no, and nothing else.
    assert parse_upload(bad, TYPES[fmt]).count


def test_what_stands_in_a_text_is_no_mark():
    texts = ["[" * 100, "{" * 100, "," * 100, '\\"[[[', '"' * 9, "\\", "é[", "]" * 100, ""]
    payload = json.dumps([{"a": text} for text in texts]).encode()
    limits = ParserLimits(max_json_depth=2, max_cells=2 + 5 * len(texts))
    assert [record["a"] for record in extract_records(payload, "json", limits)] == texts


def test_a_number_that_is_too_long_to_read_is_refused():
    with pytest.raises(PayloadError, match="invalid_json"):
        parse_upload(b"[" + b"1" * 5000 + b"]", "application/json")


@pytest.mark.parametrize("payload", [b'[{"a": "[[[[', b'[{"a": "\\', b'["', b'[{"a": "x\\"'])
def test_a_text_that_never_ends_is_refused(payload):
    with pytest.raises(PayloadError, match="invalid_json"):
        parse_upload(payload, "application/json")


# -- a file as it is made for harm ---------------------------------------------------

SMALL_AND_COSTLY = {
    # 38 KiB: four thousand names, and rows of one cell.
    "many_names_and_short_rows": (
        "csv",
        ",".join(f"{n:x}" for n in range(4000)).encode() + b"\n" + b"1\n" * 9500,
    ),
    "many_empty_lists": ("json", b"[" + b"[]," * 1_100_000 + b"[]]"),
    "many_empty_objects": ("json", b"[" + b"{}," * 1_100_000 + b"{}]"),
    "one_list_in_a_record": ("json", b'[{"a":[' + b"0," * 2_100_000 + b"0]}]"),
    "a_quote_that_is_never_closed": ("csv", b'a,b\n"' + b"x\n" * 4_000_000),
    "one_line_without_an_end": ("csv", b"a,b\n" + b"x" * 9_000_000),
    # 265 KB that would be six gigabytes of rows.
    "one_long_name_and_many_rows": ("csv", b"a" * 65_000 + b"\n" + b"1\n" * 100_000),
    "many_names_in_an_object": (
        "json",
        b'[{"x": {' + b",".join(b'"%d": 1' % n for n in range(700_000)) + b"}}]",
    ),
    "nothing_but_ends": ("json", b"]" * 9_000_000),
    "very_short_lines": ("biscuit_stream", b"x,y\n" + b"ab \n" * 2_000_000),
}


def _most_memory(work) -> int:
    tracemalloc.start()
    try:
        work()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("name", SMALL_AND_COSTLY)
def test_a_small_file_cannot_ask_for_much(name):
    fmt, payload = SMALL_AND_COSTLY[name]

    def read() -> None:
        with pytest.raises(PayloadError) as refused:
            parse_upload(payload, TYPES[fmt])
        assert refused.value.args[0] in {
            "too_many_columns",
            "too_many_cells",
            "csv_record_too_long",
            "column_names_too_long",
            "invalid_json",
            "too_many_records",
        }

    # As text once, and for a file of one line the part of it that is looked at.
    assert _most_memory(read) < 2 * len(payload) + 4 * 1024 * 1024


def test_a_character_that_was_cut_does_not_cost_the_rest():
    """One half among millions of other escapes."""
    rest = rb"\n" * 2_000_000
    halves = {b"": 0, rb"\ud83d": 1, rb"\ud83d\ude00": 0}
    for half, replaced in halves.items():
        payload = b'[{"mac":"x","ssid":"' + half + rest + b'"}]'
        found = []
        most = _most_memory(
            lambda payload=payload, found=found: found.append(
                parse_upload(payload, "application/json")
            )
        )
        assert most < 5 * len(payload)
        ((record,),) = (parsed.records for parsed in found)
        assert record["ssid"].count("\ufffd") == replaced


def test_an_envelope_in_an_envelope_is_looked_into_once():
    """However deep it is. Twice at each level would be for ever."""
    for name in ("data", "a"):
        depth = DEFAULT_LIMITS.max_json_depth - 1
        empty = b'{"%s":' % name.encode() * depth + b"{}" + b"}" * depth
        assert len(extract_records(empty, "json")) == 1
        full = empty.replace(b"{}", b'{"items":[{"MAC":"x"},{"MAC":"y"}]}')
        limits = ParserLimits(max_json_depth=100)
        assert parse_upload(full, "application/json", limits).count == 2


def test_the_name_of_a_collection_is_not_repeated_whole():
    name = "k" * 100_000
    body = {"format": "biscuit-observations", "version": 1, name: [{"mac": "x"}] * 3}
    records = parse_upload(json.dumps(body).encode(), "application/json").records
    assert [record["_source_collection"] for record in records] == ["k" * 80] * 3


def test_a_record_of_a_biscuit_export_may_have_as_many_fields_as_any():
    most = DEFAULT_LIMITS.max_columns
    for fields, fits in ((most, True), (most + 1, False)):
        record = {"mac": "x", **{f"f{n}": 1 for n in range(1, fields)}}
        body = {"format": "biscuit-observations", "version": 1, "wifi": [record]}
        payload = json.dumps(body).encode()
        if fits:
            assert parse_upload(payload, "application/json").count == 1
        else:
            with pytest.raises(PayloadError, match="too_many_columns"):
                parse_upload(payload, "application/json")


def test_what_an_export_says_about_itself_is_kept_up_to_a_length():
    most = parser.MAX_METADATA_PART
    body = {
        "format": "biscuit-observations",
        "version": 1,
        "drive": {"name": "x" * (most - len('{"name": ""}'))},
        "includes": ["wifi"],
        "wifi": [{"mac": "x"}],
    }
    about = parse_upload(json.dumps(body).encode(), "application/json").source_metadata
    assert (about["drive"], about["includes"]) == (body["drive"], ["wifi"])
    assert "too_long_to_keep_here" not in about

    body["drive"]["name"] += "x"
    body["includes"] = ["wifi" * most]
    about = parse_upload(json.dumps(body).encode(), "application/json").source_metadata
    assert about == {
        "source_format": "biscuit-observations",
        "source_version": 1,
        "too_long_to_keep_here": ["drive", "includes"],
    }


def test_rows_with_nothing_in_them_are_left_out_and_cost_nothing():
    payload = b"a,mac\n" + (b"," * 250 + b"\n") * 20_000 + b"1,2\n"
    assert _most_memory(lambda: parse_upload(payload, "text/csv")) < 1024 * 1024
    assert parse_upload(payload, "text/csv").count == 1


def test_the_records_of_a_file_do_not_all_exist_at_once():
    payload = _table(14, 20_000)
    parsed = parse_upload(payload, "text/csv")
    assert parsed.count == 20_000

    def go_through() -> None:
        assert sum(1 for _ in parsed.records) == 20_000

    held = _most_memory(lambda: list(parsed.records))
    assert _most_memory(go_through) < held / 20
    assert _most_memory(lambda: parse_upload(payload, "text/csv")) < held / 20


# -- a good file ---------------------------------------------------------------------


def test_the_limits_leave_room_for_the_largest_export():
    """A WiGLE file has 14 columns, and a hundred thousand rows of it are 10 MiB."""
    assert DEFAULT_LIMITS.max_records * 14 < DEFAULT_LIMITS.max_cells
    assert DEFAULT_LIMITS.max_records * (4 + 14) < DEFAULT_LIMITS.max_cells  # as JSON
    assert DEFAULT_LIMITS.max_columns > 14 * 10


cells = st.text(st.sampled_from('ab ,"\n\r;é\x00'), max_size=6)
names = st.lists(st.sampled_from(["MAC", "SSID", "Type", "mac", "", " Name ", "x"]), max_size=5)


def _as_before(text: str) -> list[dict[str, object]] | None:
    """What a file says, worked out in the plainest way. None: it is refused."""
    rows = [
        row
        for row in csv.reader(io.StringIO(text, newline=""), strict=True)
        if any(cell.strip() for cell in row)
    ]
    if not rows:
        return None
    head = [cell.strip() for cell in rows[0]]
    named = [name.casefold() for name in head if name]
    if "\x00" in "".join(head) or len(set(named)) < len(named):
        return None
    if not {"mac", "ssid", "name"} & set(named):
        return None  # no column says who was heard
    records = []
    for number, row in enumerate(rows[1:], start=2):
        record: dict[str, object] = {}
        for column, name in enumerate(head):
            if name:
                record[name] = row[column] if column < len(row) else ""
        if len(row) > len(head):
            record["_extra_columns"] = row[len(head) :]
        records.append({**record, "_source_format": "csv", "_source_row_number": number})
    return records


@given(head=names, rows=st.lists(st.lists(cells, max_size=6), max_size=6))
def test_every_row_of_a_table_is_read_as_it_stands(head, rows):
    written = io.StringIO()
    csv.writer(written).writerows([head, *rows])
    text = written.getvalue()
    expected = _as_before(text)
    payload = text.encode()
    if expected is None:
        with pytest.raises(PayloadError):
            parse_upload(payload, "text/csv")
        return
    parsed = parse_upload(payload, "text/csv")
    assert parsed.count == len(expected)
    for _ in range(2):  # they can be gone through again
        assert list(parsed.records) == expected


@given(
    rows=st.integers(0, 6),
    columns=st.integers(1, 6),
    limits=st.builds(
        ParserLimits,
        max_records=st.integers(1, 6),
        max_columns=st.integers(1, 6),
        max_cells=st.integers(1, 40),
    ),
    fmt=st.sampled_from(["csv", "json"]),
)
def test_a_file_passes_when_it_is_within_every_limit(rows, columns, limits, fmt):
    payload = _table(columns, rows) if fmt == "csv" else _objects(columns, rows)
    if fmt == "csv":
        cells = columns * (rows + 1)
    else:
        cells = 2 + rows * (4 + columns - 1) + max(0, rows - 1)
    fits = (
        rows <= limits.max_records
        and cells <= limits.max_cells
        # Without a row there is no JSON object that has columns.
        and (columns <= limits.max_columns or (fmt == "json" and not rows))
    )
    try:
        parsed = parse_upload(payload, TYPES[fmt], limits)
    except PayloadError as refused:
        assert not fits, refused
    else:
        assert fits
        assert parsed.count == rows == len(list(iter_records(payload, fmt, limits)))


# -- through the service -------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_a_file_that_asks_for_too_much_is_refused_and_not_kept(tmp_path, fmt):
    payload = (_table if fmt == "csv" else _objects)(300, 2)

    async def body(client, receiver):
        _, token = await receiver.add_source("Node North")
        response = await client.post(
            INGEST_PATH,
            data=payload,
            headers={**bearer(token), "Content-Type": TYPES[fmt]},
        )
        assert response.status == 400
        assert await response.json() == {"error": "too_many_columns"}
        assert receiver.archive_bytes == 0
        assert (await receiver.status())["uploads"] == 0

    run(with_ingest(make_config(tmp_path), body))


def test_an_upload_from_before_the_limits_is_not_lost(tmp_path, monkeypatch):
    """The index is made anew out of the archive, which holds what was accepted then."""
    config = make_config(tmp_path)
    payload = _table(300, 40)
    with pytest.raises(PayloadError, match="too_many_columns"):
        parse_upload(payload, "text/csv")

    async def before(client, receiver):
        _, token = await receiver.add_source("Node North")
        response = await client.post(
            INGEST_PATH, data=payload, headers={**bearer(token), "Content-Type": "text/csv"}
        )
        assert response.status == 200, await response.text()

    with monkeypatch.context() as then:
        then.setattr(receiver_module, "parse_upload", _with(ARCHIVE_LIMITS))
        run(with_ingest(config, before))
    for path in (tmp_path / "data").glob("*.sqlite3*"):
        path.unlink()

    async def after(_client, receiver):
        status = await receiver.status()
        assert (status["uploads"], status["observations"]) == (1, 40)
        assert status["quarantined"] == 0

    run(with_ingest(config, after))
    shutil.rmtree(tmp_path / "data")


def _with(limits: ParserLimits):
    return lambda payload, content_type, _limits: parser.parse_upload(payload, content_type, limits)


def test_the_archive_is_read_under_the_limits_of_the_time_before():
    """Which had no other. What passes them once was accepted, and is not to be lost."""
    wide = {
        "too_many_records": ("csv", _table(1, DEFAULT_LIMITS.max_records + 1)),
        "too_many_columns": ("csv", _table(DEFAULT_LIMITS.max_columns + 1, 2)),
        "too_many_cells": ("csv", _table(250, DEFAULT_LIMITS.max_cells // 250)),
        "column_names_too_long": ("csv", b"mac," + b"a" * 65_000 + b"\n" + b"1\n" * 1100),
        "csv_record_too_long": ("csv", b"a,mac\n" + b"x" * 40_000 + b"," + b"y" * 40_000),
    }
    for error, (fmt, payload) in wide.items():
        with pytest.raises(PayloadError, match=error):
            parse_upload(payload, TYPES[fmt])
        assert parse_upload(payload, TYPES[fmt], ARCHIVE_LIMITS).count
    assert ARCHIVE_LIMITS.max_records == 250_000
    assert ARCHIVE_LIMITS.max_json_depth == 64


@pytest.mark.parametrize("kept_as", ["as now", "as before"])
def test_an_upload_with_a_long_drive_is_there_after_a_restart(tmp_path, monkeypatch, kept_as):
    """An earlier release put all of the drive beside the payload."""
    config = make_config(tmp_path)
    track = [{"lat": n / 1000, "lon": 0.5} for n in range(30_000)]
    body = {"format": "biscuit-observations", "version": 1, "drive": {"track": track}}
    payload = json.dumps({**body, "wifi": [{"MAC": "02:00:00:00:00:01"}]}).encode()
    if kept_as == "as before":
        monkeypatch.setattr(parser, "MAX_METADATA_PART", 2**40)

    async def before(client, receiver):
        _, token = await receiver.add_source("Node North")
        headers = {**bearer(token), "Content-Type": "application/json"}
        response = await client.post(INGEST_PATH, data=payload, headers=headers)
        assert response.status == 200, await response.text()

    async def after(_client, receiver):
        status = await receiver.status()
        assert (status["uploads"], status["observations"]) == (1, 1)
        assert (status["quarantined"], status["integrity_warnings"]) == (0, 0)

    run(with_ingest(config, before))
    (about,) = (tmp_path / "data").glob("archive/incoming/*/*/metadata.json")
    if kept_as == "as before":
        about.write_text(json.dumps(json.loads(about.read_text()), indent=2))
        assert about.stat().st_size > 1024 * 1024
    else:
        assert about.stat().st_size < 1024
    run(with_ingest(config, after))
    for path in (tmp_path / "data").glob("*.sqlite3*"):
        path.unlink()
    run(with_ingest(config, after))


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        ("MAC,SSID", [({"MAC": "x", "SSID": "y"}, 3)]),
        # Not the names of columns, so the line above has them.
        ("p,q", [({"WigleWifi-1.6": "p", "a": "q"}, 2), ({"WigleWifi-1.6": "x", "a": "y"}, 3)]),
    ],
)
def test_the_line_before_the_names_is_left_out(second, expected):
    records = extract_records(f"WigleWifi-1.6,a\n{second}\nx,y\n".encode(), "csv")
    for record, (row, number) in zip(records, expected, strict=True):
        assert record == {**row, "_source_format": "csv", "_source_row_number": number}


def test_a_table_that_is_not_utf_8_is_named():
    with pytest.raises(PayloadError, match=r"^invalid_csv_encoding$"):
        parse_upload(b"a,b\n\xff,1", "text/csv")
