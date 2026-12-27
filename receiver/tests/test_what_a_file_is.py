"""An upload is read for what it is, and refused when it is no recording.

What the lines of a Biscuit say is in ``test_device_lines.py``.
"""

from __future__ import annotations

import asyncio
import json
import threading
import tracemalloc
from contextlib import contextmanager
from pathlib import Path

import hypothesis
import pytest
from hypothesis import strategies as st
from service_helpers import CSV_UPLOAD, bearer, make_config, run, with_ingest

from wardrive_receiver import fields
from wardrive_receiver.database import normalise_record
from wardrive_receiver.models import LABEL, as_label
from wardrive_receiver.parser import PayloadError, extract_records, parse_upload
from wardrive_receiver.service.data_api import clean_address
from wardrive_receiver.service.ingest import INGEST_PATH

TABLE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "device_lines.v1.json"


def _row(**record):
    return normalise_record(record, "u" * 32, 1)


# -- a file in which nobody was heard, and a file that is something else --------------


@pytest.mark.parametrize(
    ("payload", "content_type"),
    [
        (b"{}", "application/json"),
        (b"[1, 2]", "application/json"),
        (b'{"error": "not found", "status": 404}', "application/json"),
        (b'{"type": "about:blank", "title": "Not Found"}', "application/problem+json"),
        (b'{"observations": [{"rssi": -50}, {"mac": "", "ssid": null}]}', "application/json"),
        (b"<html>\n<head><title>Sign in</title></head>\n</html>\n", "text/csv"),
        (b"time,direction,text\n1,in,x\n", "text/plain"),
        (b"MAC;SSID;RSSI\n02:00:00:00:00:01;x;-50\n", "text/csv"),
        (b"Dear all, there is nothing here\n", "text/plain"),
        (b"STATUS:1:Ready\nRSP:stopscan:OK\n", "text/plain"),
        (b'{"v": 1}\nSTATUS:1:Ready\n', "text/plain"),
        (b'[{"type": "DATA:STATS", "data": "1,2"}]', "application/json"),
        (b'[{"type": "DATA:AP", "data": {"RSSI": -50}}]', "application/json"),
        (b'[{"mac": " "}]', "application/json"),
        (b'{"format":"biscuit-observations","version":1,"wifi":[{"x":1}]}', "application/json"),
    ],
)
def test_a_file_that_names_nobody_and_no_place_is_refused(tmp_path, payload, content_type):
    async def body(client, receiver):
        _, token = await receiver.add_source("Node North")
        response = await client.post(
            INGEST_PATH, data=payload, headers={**bearer(token), "Content-Type": content_type}
        )
        assert response.status == 400
        assert await response.json() == {"error": "no_supported_records"}
        assert (await receiver.status())["uploads"] == 0

    run(with_ingest(make_config(tmp_path), body))


@pytest.mark.parametrize(
    ("payload", "content_type"),
    [
        (b"[]", "application/json"),
        (b'{"observations": []}', "application/json"),
        (b'{"format": "biscuit-observations", "version": 1, "wifi": []}', "application/json"),
        (b"\n".join(CSV_UPLOAD.split(b"\n")[:2]), "text/csv"),
        (b"MAC,SSID,RSSI\n", "text/plain"),
    ],
)
def test_a_drive_that_heard_nobody_is_accepted(payload, content_type):
    assert parse_upload(payload, content_type).count == 0


@pytest.mark.parametrize(
    "name",
    [
        *(*fields.ADDRESS, *fields.NAME, *fields.CELL_ID, *fields.NR_CELL_ID),
        *(*fields.AREA, *fields.TRACKING_AREA, *fields.BASE_STATION),
    ],
)
def test_one_record_that_names_somebody_is_enough(name):
    for spelling in (name, name.upper(), name.replace("_", " ")):
        payload = json.dumps([{"x": 1}, {spelling: "one"}]).encode()
        assert parse_upload(payload, "application/json").count == 2
        assert parse_upload(f"x,{spelling}\n1,one\n".encode(), "text/csv").count == 1


@pytest.mark.parametrize("kind", ["DATA:AP", "data:ap", " Data:Ap"])
@pytest.mark.parametrize("named", ["type", "frame", "eventType", "event_type"])
@pytest.mark.parametrize("within", ["data", "fields", "payload"])
def test_an_event_that_wraps_a_record_is_one(kind, named, within):
    record = {"MAC": "02:00:00:00:00:01", "SSID": "Home"}
    for data in (record, "Home,02:00:00:00:00:01,6,-50,WPA2"):
        payload = json.dumps({named: kind, within: data}).encode()
        (found,) = parse_upload(payload, "application/json").records
        row = _row(**found)
        assert (row["mac"], row["ssid"]) == ("02:00:00:00:00:01", "Home")
        assert (row["record_type"], row["source_collection"]) == ("DATA:AP", "wifi")


def test_what_stands_beside_the_record_of_an_event_belongs_to_it():
    beside = {"timestamp": 1796274000, "lat": 54.5, "lon": -1.5, "rssi": -1, "altitude": 7}
    for data in ({"MAC": "x", "RSSI": -50}, "Home,02:00:00:00:00:01,6,-50,WPA2"):
        row = _row(type="DATA:AP", data=data, **beside)
        assert row["mac"]
        assert row["timestamp"] == "2026-12-03T05:00:00+00:00"
        assert (row["latitude"], row["longitude"], row["altitude"]) == (54.5, -1.5, 7)
        assert row["rssi"] == -50
        # A rule that asks for a field finds the record's, and not the whole line as one.
        event = {"type": "DATA:AP", "payload": data, **beside}
        said = fields.read_event(fields.Fields(event))
        assert said["RSSI"] == -50
        assert not {"rssi", "payload"} & said.keys()


def test_what_a_document_says_counts_and_not_the_type_it_is_sent_as():
    document = b'\n[{"mac": "02:00:00:00:00:01", "ssid": "x"}]'
    for content_type in ("text/csv", "application/vnd.ms-excel", "text/plain", "x/y", None):
        parsed = parse_upload(document, content_type)
        assert (parsed.format, parsed.count) == ("json", 1), content_type


@pytest.mark.parametrize("name", ["", "-", "\u0414\u043e\u043c", "\u5bb6"])
def test_a_list_on_one_line_is_no_table_for_its_first_name(name):
    # Split at its commas, one part of it is no more than the name of a column.
    document = json.dumps([{"mac": "02:00:5E:12:34:56", "ssid": name, "rssi": -50}])
    for content_type in ("text/plain", "application/octet-stream", "text/csv", None):
        assert parse_upload(document.encode(), content_type).format == "json"


def test_a_table_is_known_by_any_name_that_the_index_reads():
    table = b"record,address,name,lat,lon\nDATA:BT,02:00:00:00:00:01,Watch,54.5,-1.5\n"
    for payload in (table, b"WigleWifi-1.6,app\n" + table):
        for content_type in ("text/csv", "text/plain", None):
            (record,) = parse_upload(payload, content_type).records
            assert record["address"] == "02:00:00:00:00:01"


def test_what_makes_a_file_a_recording_is_what_the_index_reads():
    columns = {
        "mac": fields.ADDRESS,
        "ssid": fields.NAME,
        "cell_id": fields.CELL_ID,
        "nci": fields.NR_CELL_ID,
    }
    for column, known in columns.items():
        for name in known:
            assert _row(**{name: "one"})[column] == "one", name
    for latitude in fields.LATITUDE:
        for longitude in fields.LONGITUDE:
            row = _row(**{latitude: 54.5, longitude: "-1.5"})
            assert (row["latitude"], row["longitude"]) == (54.5, -1.5)


@pytest.mark.parametrize("payload", [b"", b" \n", b"\xef\xbb\xbf", "\u2003\n\u00a0".encode()])
@pytest.mark.parametrize("content_type", [None, "text/plain", "text/csv"])
def test_a_file_with_nothing_in_it_is_said_to_be_empty(payload, content_type):
    with pytest.raises(PayloadError, match=r"^empty_payload$"):
        parse_upload(payload, content_type)


# -- text and numbers that JSON allows and nothing else does ---------------------------


@pytest.mark.parametrize(
    ("written", "read"),
    [
        (r"cut \ud83d", "cut \ufffd"),
        (r"\ude00 cut", "\ufffd cut"),
        (r"\ud83d\ud83d\ude00", "\ufffd\N{GRINNING FACE}"),
        (r"\uD83D\uDE00", "\N{GRINNING FACE}"),
        # A backslash, and letters.
        (r"\\ud83d", r"\ud83d"),
        (r"\\\ud83d", "\\\ufffd"),
    ],
)
def test_a_name_that_was_cut_inside_a_character_is_kept(tmp_path, written, read):
    payload = f'[{{"mac": "02:00:00:00:00:01", "ssid": "{written}"}}]'.encode()

    async def body(client, receiver):
        _, token = await receiver.add_source("Node North")
        response = await client.post(INGEST_PATH, data=payload, headers=bearer(token))
        assert response.status == 200, await response.text()
        page = await receiver.read(receiver.database.list_observations_sync)
        assert [item["ssid"] for item in page["items"]] == [read]

    run(with_ingest(make_config(tmp_path), body))


WIGLE_1_4 = (
    "MAC,SSID,AuthMode,FirstSeen,Channel,RSSI,CurrentLatitude,CurrentLongitude,"
    "AltitudeMeters,AccuracyMeters,Type"
)


@pytest.mark.parametrize(
    "name",
    [
        *("Flat 4, 12 Mill Lane", "A, B, C, D", ",", ",,,", " a ,b ", "Anna, home_nomap"),
        # A name that tries to look like the cells behind it.
        *("a,b,2026-10-12 10:00", "2026-10-12 10:00:00,1", ",[WPA2],2026-10-12 10:00,6,-1"),
    ],
)
@pytest.mark.parametrize("more", ["", ",", ",x,2026"])
def test_a_name_with_commas_and_no_quotation_marks_moves_nothing(name, more):
    row = f"02:00:5E:00:53:01,{name},[WPA2],2026-10-12 13:47:21,6,-58,54.5,-31.1,81.25,8,WIFI"
    (record,) = extract_records(f"{WIGLE_1_4}\n{row}{more}\n".encode(), "csv")
    seen = _row(**record)
    assert (seen["ssid"], seen["auth_mode"], seen["channel"]) == (name, "[WPA2]", 6)
    assert (seen["latitude"], seen["longitude"], seen["altitude"]) == (54.5, -31.1, 81.25)
    assert (seen["accuracy"], seen["record_type"]) == (8, "WIFI")
    assert record.get("_extra_columns", []) == more.split(",")[1:]


@pytest.mark.parametrize(
    "table",
    [
        b"MAC,SSID,Type\n02:00:5E:00:53:01,Cafe,WIFI,a,b\n",  # there is no time to go by
        b"FirstSeen,MAC,SSID\n2026-10-12 13:47:21,02:00:5E:00:53:01,Cafe,a,b\n",
        b"MAC,SSID,FirstSeen\n02:00:5E:00:53:01,Cafe,2026-10-12 13:47:21,a,b\n",
        b"MAC,FirstSeen\n02:00:5E:00:53:01,2026-10-12 13:47:21,a,b\n",
        # The last time that something was heard is no comma in the name.
        b"MAC,SSID,FirstSeen,LastSeen\n"
        b"02:00:5E:00:53:01,Cafe,2026-10-12 13:47:21,2026-10-12 13:47:22,a,b\n",
    ],
)
def test_cells_too_many_at_the_end_of_a_row_stay_there(table):
    (record,) = extract_records(table, "csv")
    assert record["_extra_columns"] == ["a", "b"]
    assert record.get("SSID", "Cafe") == "Cafe"


def test_a_value_that_is_no_json_is_no_value():
    payload = b'[{"mac": "x", "rssi": NaN, "channel": -Infinity, "ssid": "NaN"}]'
    (record,) = extract_records(payload, "json")
    assert record == {"mac": "x", "rssi": None, "channel": None, "ssid": "NaN"}
    (record,) = extract_records(b'[{"mac": 1e999, "a": [-1e999, 1.5, 10e2]}]', "json")
    assert record == {"mac": None, "a": [None, 1.5, 1000.0]}


@pytest.mark.parametrize(
    ("said", "read"),
    [
        *((form, "2026-12-26T10:15:00") for form in ("2026-12-26 10:15:00", "20261226101500")),
        ("2026-12-26T10:15:00z", "2026-12-26T10:15:00+00:00"),
        ("2026-12-26 10:15:00 UTC", "2026-12-26T10:15:00+00:00"),
        ("2026-12-26 10:15:00 gmt", "2026-12-26T10:15:00+00:00"),
        ("2026-12-26T12:15:00+02:00", "2026-12-26T10:15:00+00:00"),
        ("2026-1-5 1:02:03", "2026-01-05T01:02:03"),
        ("20261226", "2026-12-26T00:00:00"),
        # Not the hour that its ninth digit is not in front of.
        ("20261226101", None),
        ("26/12/2026 10:15", None),
        (4102444799.9999995, None),
        ("1970-01-01 00:00:00", None),
    ],
)
def test_a_time_is_read_or_left_out(said, read):
    assert _row(MAC="x", FirstSeen=said)["timestamp"] == read
    # One that says nothing leaves room for the next.
    row = _row(MAC="x", FirstSeen=said, LastSeen="2026-12-27 01:00:00")
    assert row["timestamp"] == (read or "2026-12-27T01:00:00")


# -- the answer ------------------------------------------------------------------------


def test_the_answer_says_how_many_lines_held_no_observation(tmp_path):
    line = b"DATA:AP:Home,02:00:00:00:00:01,6,-50,WPA2\n"
    recording = line + b"ERROR:Busy\n" + line + b"\nDATA:AP:Ho"

    async def body(client, receiver):
        _, token = await receiver.add_source("Node North")

        async def send(payload, key):
            headers = {**bearer(token), "Idempotency-Key": key, "Content-Type": "text/csv"}
            response = await client.post(INGEST_PATH, data=payload, headers=headers)
            assert response.status == 200, await response.text()
            return await response.json()

        first = await send(recording, "one")
        assert (first["format"], first["records"], first["skipped"]) == ("biscuit_stream", 2, 2)
        again = await send(recording, "one")
        assert again == {**first, "status": "duplicate"}
        table = await send(CSV_UPLOAD, "two")
        assert (table["format"], table["records"], table["skipped"]) == ("csv", 2, 0)
        kept = await asyncio.to_thread(receiver.database.get_upload_sync, first["upload_id"])
        assert kept["source_metadata"] == {"skipped_lines": 2}

    run(with_ingest(make_config(tmp_path), body))


def test_a_header_that_is_no_text_does_no_harm(tmp_path):
    async def body(client, receiver):
        _, token = await receiver.add_source("Node North")
        reader, writer = await asyncio.open_connection(client.host, client.port)
        writer.write(
            f"POST {INGEST_PATH} HTTP/1.1\r\nHost: receiver\r\nConnection: close\r\n"
            f"Authorization: Bearer {token}\r\nContent-Length: {len(CSV_UPLOAD)}\r\n".encode()
            + b"Content-Type: text/csv; charset=\xff\xfe\r\n\r\n"
            + CSV_UPLOAD
        )
        answer = await asyncio.wait_for(reader.read(), 10)
        writer.close()
        assert answer.startswith(b"HTTP/1.1 200 "), answer
        (upload,) = (await receiver.read(receiver.database.list_uploads_sync))["items"]
        assert upload["content_type"] == "text/csv; charset=??"

    run(with_ingest(make_config(tmp_path), body))


# -- whatever is sent -------------------------------------------------------------------

LINES = [entry["line"] for entry in json.loads(TABLE.read_text(encoding="utf-8"))["lines"]]
NAMES = [
    *(*fields.ADDRESS, *fields.NAME, *fields.LATITUDE, *fields.LONGITUDE, *fields.CELL_ID),
    *("type", "radio", "technology", "FirstSeen", "RSSI", "Channel", "Frequency", "SF"),
    *("serviceUUIDs", "companyId", "manufacturerData", "MCC", "spamHint", "category", "data"),
    *("_record_type", "_source_collection", "observations", "format", "version", "drive"),
]
HARD_TEXTS = [
    *("9" * 5000, "[" * 20_000, '{"a":' * 1000, "-" + "9" * 400, "0x" + "f" * 300),
    *("1e999", "nan", "-inf", "\x00", "1_0", "\u0661", "LTE", "GSM", "Sub-GHz+", "DATA:AP"),
    *("biscuit-observations", "310260_7033_17811", "2026-12-24T07:30:00+99:00"),
    *("0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-05:00", "a,b", '"', "\r"),
]
texts = st.one_of(
    st.text(st.characters(exclude_categories=()), max_size=8),  # with halves of characters
    st.sampled_from(HARD_TEXTS),
)
values = st.recursive(
    st.one_of(
        texts,
        st.none(),
        st.booleans(),
        st.integers(),
        st.floats(),
        st.sampled_from([10**400, -(10**4299), 2**63, 1e300]),
    ),
    lambda inner: st.one_of(
        st.lists(inner, max_size=3), st.dictionaries(st.sampled_from(NAMES), inner, max_size=4)
    ),
    max_leaves=12,
)
documents = values.map(lambda value: json.dumps(value).encode())
tables = st.builds(
    lambda head, rows: "\n".join(",".join(row) for row in [head, *rows]).encode(
        "utf-8", "surrogatepass"
    ),
    st.lists(st.sampled_from(NAMES), min_size=1, max_size=5),
    st.lists(st.lists(texts, max_size=6), max_size=3),
)
recordings = st.lists(
    st.one_of(
        st.sampled_from(LINES),
        st.builds(
            lambda frame, body: f"DATA:{frame}:{body}",
            st.sampled_from(["AP", "BT", "NODEAP", "NODEBT", "FLOCK", "FLOCKSIG", "META", ""]),
            st.lists(texts, max_size=7).map(",".join),
        ),
        st.builds(lambda line, at: line[:at], st.sampled_from(LINES), st.integers(0, 60)),
    ),
    max_size=5,
).map(lambda lines: "\n".join(lines).encode("utf-8", "surrogatepass"))
content_types = st.sampled_from(
    ["text/csv", "application/json", "text/plain", "x/y+json", "a", ";", None]
)


@contextmanager
def _service(tmp_path):
    """A receiver in a thread, and a way to ask it from outside of its event loop."""
    ready = threading.Event()
    shared = {}

    async def body(client, receiver):
        _, token = await receiver.add_source("Node North", 10_000)
        done = asyncio.Event()
        shared.update(client=client, token=token, loop=asyncio.get_running_loop(), done=done)
        ready.set()
        await done.wait()

    config = make_config(tmp_path, aggregate_per_minute=100_000)
    thread = threading.Thread(target=run, args=(with_ingest(config, body),), daemon=True)
    thread.start()
    assert ready.wait(10)
    try:

        async def send(payload, content_type):
            headers = bearer(shared["token"])
            if content_type is not None:
                headers["Content-Type"] = content_type
            async with shared["client"].post(INGEST_PATH, data=payload, headers=headers) as answer:
                return answer.status, await answer.json()

        yield lambda *upload: asyncio.run_coroutine_threadsafe(
            send(*upload), shared["loop"]
        ).result(10)
    finally:
        shared["loop"].call_soon_threadsafe(shared["done"].set)
        thread.join(10)


def test_no_field_can_hold_what_the_index_cannot_take(tmp_path):
    """Every hard text in every field, each in a record of its own."""
    records = [
        {"MAC": "02:00:00:00:00:01", "type": kind, name: text}
        for name in NAMES
        for text in HARD_TEXTS
        for kind in ("WIFI", "LTE")
    ]
    with _service(tmp_path) as send:
        status, said = send(json.dumps(records).encode(), "application/json")
        assert (status, said.get("records")) == (200, len(records)), said


def test_whatever_a_node_sends_is_stored_or_is_its_own_mistake(tmp_path):
    seen = set()
    with _service(tmp_path) as send:

        @hypothesis.settings(max_examples=300, deadline=None, database=None)
        @hypothesis.given(st.one_of(documents, tables, recordings, st.binary()), content_types)
        def answer(payload, content_type):
            status, said = send(payload, content_type)
            assert status in {200, 400, 415}, said
            seen.add(said.get("format", status))
            if status == 200:
                assert said["records"] >= 0
                parsed = parse_upload(payload, content_type)
                assert (parsed.format, parsed.count) == (said["format"], said["records"])
            else:
                with pytest.raises(PayloadError):
                    parse_upload(payload, content_type)

        answer()
    # All three kinds have been stored, and something has been refused.
    assert {"csv", "json", "biscuit_stream", 400} <= seen


def test_every_device_that_is_stored_can_be_asked_for():
    for said, stored in (
        (" 02:00:00:00:00:01\n", "02:00:00:00:00:01"),
        ("02:00\x00:01", "02:00\ufffd:01"),
        ("a\u2028b", "a\ufffdb"),
        ("a" * 200, "a" * 64),
    ):
        row = _row(mac=said, NodeMAC=said)
        assert row["mac"] == row["node_mac"] == clean_address(stored) == stored


def test_a_label_takes_no_more_room_than_it_has():
    long = "\ufdfa" * 1_000_000  # one character that is written as eighteen
    tracemalloc.start()
    try:
        label = as_label(long, "UNKNOWN")
        assert tracemalloc.get_traced_memory()[1] < 1_000_000
    finally:
        tracemalloc.stop()
    assert label == "UNKNOWN" or LABEL.fullmatch(label)


@hypothesis.given(st.dictionaries(st.sampled_from(NAMES), texts, max_size=6))
def test_every_label_that_is_stored_can_be_asked_for(record):
    row = _row(**record)
    for column in ("radio_type", "technology", "detection_category"):
        assert LABEL.fullmatch(row[column]), (column, row[column])
