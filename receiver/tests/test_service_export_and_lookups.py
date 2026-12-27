"""Export, lookup lists and detection signatures on the admin socket.

As in ``test_service_map_and_searches.py``: the real admin application in
front of a real, started receiver, with uploads accepted through its own
ingest path. The network is replaced only where a lookup list is fetched; the
fetcher itself is tested against a local TLS server at the end.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import shutil
import socket
import ssl
import subprocess
import xml.etree.ElementTree as ET  # nosec B405 - parses this test's own output
from pathlib import Path
from typing import Any

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.abc import AbstractResolver  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402
from service_helpers import make_config, run  # noqa: E402

from wardrive_receiver import database as database_module  # noqa: E402
from wardrive_receiver import lookup_lists  # noqa: E402
from wardrive_receiver.exports import FORMATS  # noqa: E402
from wardrive_receiver.service import lookups  # noqa: E402
from wardrive_receiver.service import receiver as receiver_module  # noqa: E402
from wardrive_receiver.service.admin import build_admin_app  # noqa: E402
from wardrive_receiver.service.data_api import ACTOR_HEADER  # noqa: E402
from wardrive_receiver.service.errors import AdminError  # noqa: E402
from wardrive_receiver.service.receiver import Receiver  # noqa: E402

ACTOR = "a" * 32
UPLOAD = (
    "WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
    "MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
    "AA:BB:CC:DD:EE:FF,home-of-jo,WIFI,2026-10-12 00:01:00,54.512345,-31.187654,-58,8\n"
    '12:20:30:40:50:60,"=HYPERLINK(""http://x"")",WIFI,2026-10-12 00:01:01,54.6,-31.2,-60,8\n'
    "22:30:40:50:60:70,\uff1dSUM(1),WIFI,2026-10-12 00:01:02,,,-70,\n"
    "32:40:50:60:70:80,bell\x07name,WIFI,2026-10-12 00:01:03,54.7,-31.3,-75,8\n"
).encode()

SHARE_SAFE = {"format": "csv", "profile": "share_safe"}
EVIDENCE = {"format": "csv", "profile": "evidence", "confirm": "evidence"}

RULES_URL = "https://raw.githubusercontent.com/example/lists/main/rules.json"
OUI_URL = "https://raw.githubusercontent.com/example/lists/main/oui.json"


def _document(kind: str, items: list[dict[str, Any]]) -> bytes:
    key = "rules" if kind == "classification_rules" else "items"
    return json.dumps({"schema_version": 1, "kind": kind, key: items}).encode()


RULES = _document(
    "classification_rules",
    [
        {
            "id": "home-net",
            "technology": "WIFI",
            "category": "HOME_NETWORK",
            "confidence": 0.9,
            "match": [{"field": "SSID", "operator": "prefix", "value": "home-"}],
        }
    ],
)
RULES_V2 = _document(
    "classification_rules",
    [
        {
            "id": "home-net-2",
            "technology": "WIFI",
            "category": "HOME_NETWORK",
            "confidence": 0.8,
            "match": [{"field": "SSID", "operator": "contains", "value": "home"}],
        }
    ],
)
OUI = _document("ieee_oui", [{"prefix": "AABBCC", "bits": 24, "vendor": "Example Vendor"}])


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class FakeWeb:
    """Stands in for GitHub: serves fixed documents by address, records each fetch."""

    def __init__(self, documents: dict[str, bytes] | None = None) -> None:
        self.documents = dict(documents or {RULES_URL: RULES, OUI_URL: OUI})
        self.fetched: list[str] = []
        self.fail: AdminError | None = None

    async def __call__(self, url: str) -> bytes:
        self.fetched.append(url)
        if self.fail is not None:
            raise self.fail
        if url not in self.documents:
            raise AdminError(502, "lookup_fetch_failed")
        return self.documents[url]


def _with_receiver(tmp_path, body, *, web_: FakeWeb | None = None, upload: bytes = UPLOAD):
    config = make_config(tmp_path)
    fake = web_ or FakeWeb()

    async def scenario():
        receiver = Receiver(config, fetch=fake)
        await receiver.start()
        if upload:
            _source_id, token = await receiver.add_source("Node North")
            source = receiver.authenticate(token)
            await receiver.accept(
                token=token,
                source=source,
                payload=upload,
                content_type="text/csv",
                idempotency_key=None,
            )
        client = TestClient(TestServer(build_admin_app(receiver)))
        await client.start_server()
        try:
            return await body(client, receiver, fake)
        finally:
            await client.close()
            await receiver.stop()

    return run(scenario())


async def _json(response, status: int = 200):
    assert response.status == status, await response.text()
    return await response.json()


async def _refused(response, status: int, code: str) -> None:
    assert response.status == status, await response.text()
    assert (await response.json()) == {"error": code}


async def _audit(receiver: Receiver) -> list[dict[str, Any]]:
    return (await receiver.read(receiver.database.audit_log_sync, page_size=100))["items"]


def _rows(body: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))


# -- export: profiles ------------------------------------------------------------


def test_a_share_safe_export_redacts_drops_notes_and_coarsens(tmp_path):
    async def body(client, receiver, _fake):
        listing = await _json(await client.get("/v1/data/observations?query=home-of-jo"))
        observation_id = listing["items"][0]["id"]
        await _json(
            await client.patch(
                f"/v1/data/observations/{observation_id}",
                json={"note": "Jo's house", "review_status": "reviewed", "map_excluded": False},
            )
        )
        response = await client.post(
            "/v1/data/export",
            json={"format": "csv", "profile": "share_safe", "coordinate_decimals": 1},
            headers={ACTOR_HEADER: ACTOR},
        )
        assert response.status == 200
        payload = await response.read()
        assert response.headers["X-Export-Profile"] == "share_safe"
        assert response.headers["X-Export-Format"] == "csv"
        assert response.headers["X-Export-Rows"] == "4"
        assert response.headers["X-Export-Matched"] == "4"
        assert response.headers["X-Export-Sha256"] == _sha(payload)
        assert response.headers["Cache-Control"] == "no-store"
        rows = _rows(payload)
        assert {row["mac"] for row in rows} == {"REDACTED"}
        assert {row["ssid"] for row in rows} == {"REDACTED"}
        assert all(row["note"] == "" for row in rows)
        positioned = [row for row in rows if row["latitude"]]
        assert {row["latitude"] for row in positioned} <= {"54.5", "54.6", "54.7"}
        assert b"home-of-jo" not in payload and b"AA:BB:CC" not in payload
        assert b"Jo's house" not in payload

        (entry, *_rest) = await _audit(receiver)
        assert entry["action"] == "data_exported"
        assert entry["target_type"] == "observations"
        assert entry["details"]["sha256"] == _sha(payload)
        assert entry["details"]["rows"] == 4 and entry["details"]["coordinate_decimals"] == 1
        assert entry["details"]["actor"] == ACTOR

    _with_receiver(tmp_path, body)


def test_share_safe_keeps_two_decimals_unless_told_fewer(tmp_path):
    async def body(client, _receiver, _fake):
        asked = {"format": "json", "profile": "share_safe", "filters": {"has_gps": "1"}}
        document = json.loads(await (await client.post("/v1/data/export", json=asked)).read())
        items = document["observations"]
        assert {item["latitude"] for item in items} == {54.51, 54.6, 54.7}
        assert {item["longitude"] for item in items} == {-31.19, -31.2, -31.3}
        assert document["coordinate_decimals"] == 2
        fewer = {**asked, "format": "geojson", "coordinate_decimals": 0}
        response = await client.post("/v1/data/export", json=fewer)
        document = json.loads(await response.read())
        assert document["cookie_jar"]["coordinate_decimals"] == 0
        places = [feature["geometry"]["coordinates"] for feature in document["features"]]
        assert places == [[-31.0, 55.0]] * 3
        assert response.headers["X-Export-Rows"] == response.headers["X-Export-Matched"] == "3"

    _with_receiver(tmp_path, body)


def test_an_evidence_export_is_the_data_as_captured_and_says_so_in_the_audit(tmp_path):
    async def body(client, receiver, _fake):
        response = await client.post(
            "/v1/data/export",
            json={
                "format": "json",
                "profile": "evidence",
                "confirm": "evidence",
                "filters": {"query": "home-of-jo"},
            },
            headers={ACTOR_HEADER: ACTOR},
        )
        payload = await response.read()
        (item,) = json.loads(payload)["observations"]
        assert item["mac"] == "AA:BB:CC:DD:EE:FF" and item["ssid"] == "home-of-jo"
        assert item["latitude"] == 54.512345 and item["longitude"] == -31.187654
        # Never the raw row, wherever the fields come from.
        assert "raw_json" not in item
        (entry, *_rest) = await _audit(receiver)
        assert entry["action"] == "evidence_exported"
        assert entry["details"]["profile"] == "evidence"
        assert re.fullmatch(r"query_hmac=[0-9a-f]{32}", entry["details"]["filters"])
        assert entry["details"]["sha256"] == _sha(payload)
        assert "coordinate_decimals" not in entry["details"]

    _with_receiver(tmp_path, body)


def test_a_csv_export_never_starts_a_cell_with_a_formula(tmp_path):
    async def body(client, _receiver, _fake):
        response = await client.post(
            "/v1/data/export", json={"format": "csv", "profile": "evidence", "confirm": "evidence"}
        )
        ssids = {row["ssid"] for row in _rows(await response.read())}
        assert '\'=HYPERLINK("http://x")' in ssids
        # The full-width equals sign some input paths fold to "=".
        assert "'\uff1dSUM(1)" in ssids
        assert not any(ssid[:1] in "=+-@\uff1d" for ssid in ssids)

    _with_receiver(tmp_path, body)


def test_a_kml_export_holds_positioned_rows_as_valid_xml(tmp_path):
    async def body(client, _receiver, _fake):
        response = await client.post(
            "/v1/data/export", json={"format": "kml", "profile": "share_safe"}
        )
        payload = await response.read()
        root = ET.fromstring(payload)
        names = [
            placemark.findtext("{http://www.opengis.net/kml/2.2}name")
            for placemark in root.iter("{http://www.opengis.net/kml/2.2}Placemark")
        ]
        # Three of four have a position; none is named "REDACTED".
        assert len(names) == 3 and all(name.startswith("Observation ") for name in names)
        assert response.headers["X-Export-Rows"] == response.headers["X-Export-Matched"] == "3"
        assert b"REDACTED</name>" not in payload

        evidence = await client.post(
            "/v1/data/export", json={"format": "kml", "profile": "evidence", "confirm": "evidence"}
        )
        raw = await evidence.read()
        ET.fromstring(raw)
        assert b"\x07" not in raw and "bell�name".encode() in raw

    _with_receiver(tmp_path, body)


async def _exported(client, fmt: str, **filters) -> tuple[bytes, Any]:
    response = await client.post(
        "/v1/data/export", json={**EVIDENCE, "format": fmt, "filters": filters}
    )
    assert response.status == 200, await response.text()
    return await response.read(), response.headers


def _heard(document: bytes) -> list[dict[str, Any]]:
    """What a JSON export says, without the numbers that an install gives."""
    given = ("id", "upload_id", "source_row")
    rows = [
        {name: value for name, value in row.items() if name not in given}
        for row in json.loads(document)["observations"]
    ]
    return sorted(rows, key=lambda row: row["mac"])


@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_an_export_can_be_uploaded_to_another_receiver(tmp_path, fmt):
    async def first(client, _receiver, _fake):
        return (await _exported(client, fmt))[0], (await _exported(client, "json"))[0]

    file, said = _with_receiver(tmp_path / "one", first)

    async def second(client, _receiver, _fake):
        (upload,) = (await _json(await client.get("/v1/data/uploads")))["items"]
        about = await _json(await client.get(f"/v1/data/uploads/{upload['upload_id']}"))
        return about, (await _exported(client, "json"))[0]

    about, again = _with_receiver(tmp_path / "two", second, upload=file)
    assert _heard(again) == _heard(said) and len(_heard(said)) == 4
    assert {row["ssid"] for row in _heard(again)} >= {'=HYPERLINK("http://x")', "\uff1dSUM(1)"}
    assert about["source_metadata"] == {
        "source_format": "cookie-jar-observations",
        "source_version": 2,
        "source_profile": "evidence",
    }


def test_a_file_for_wigle_leaves_out_who_asks_not_to_be_mapped(tmp_path):
    more = "".join(
        f"52:00:00:00:00:0{number},{name},WIFI,2026-10-12 00:01:04,54.8,-31.4,-60,8\n"
        for number, name in enumerate(["cafe", "jo_nomap", "x_optout"], start=1)
    )

    async def body(client, receiver, _fake):
        file, headers = await _exported(client, "wigle")
        about, *table = file.decode().splitlines()
        assert about.startswith("WigleWifi-1.6,appRelease=")
        # Of seven, one has no position and two ask not to be mapped: they do not count. One
        # has a name that a spreadsheet would run, and no place in this format.
        assert [row["SSID"] for row in csv.DictReader(table)] == [
            "cafe",
            "bell\x07name",
            "home-of-jo",
        ]
        assert (headers["X-Export-Rows"], headers["X-Export-Matched"]) == ("3", "4")
        assert headers["X-Export-Format"] == "wigle"
        (entry, *_rest) = await _audit(receiver)
        assert entry["action"] == "evidence_exported" and entry["details"]["format"] == "wigle"
        assert (entry["details"]["rows"], entry["details"]["matched"]) == (3, 4)
        # The file with everything has them, as it was received.
        assert b"jo_nomap" in (await _exported(client, "csv"))[0]

    _with_receiver(tmp_path, body, upload=UPLOAD + more.encode())


def test_a_share_safe_file_says_so_also_when_it_is_uploaded_again(tmp_path):
    async def first(client, _receiver, _fake):
        response = await client.post("/v1/data/export", json=SHARE_SAFE)
        return await response.read()

    async def second(client, _receiver, _fake):
        (upload,) = (await _json(await client.get("/v1/data/uploads")))["items"]
        return await _json(await client.get(f"/v1/data/uploads/{upload['upload_id']}"))

    file = _with_receiver(tmp_path / "one", first)
    about = _with_receiver(tmp_path / "two", second, upload=file)
    assert about["source_metadata"]["source_profile"] == "share_safe"


def test_a_file_for_wigle_has_what_the_map_shows_and_of_that_the_newest(tmp_path, monkeypatch):
    """Rows that have no place in it take none from those that have."""
    monkeypatch.setattr(receiver_module, "MAX_EXPORT_ROWS", 3)
    line = "52:00:00:00:00:{:02X},{},{},2026-10-12 00:{:02}:00,{},-31.4,-60,8\n"
    heard = [
        *(line.format(number, "tea", "WIFI", number, 54.8) for number in range(1, 5)),
        line.format(10, "home", "WIFI", 10, 54.8),
        *(line.format(number, "tea", "ZIGBEE", number, 54.8) for number in range(20, 30)),
        "52:00:00:00:00:30,no fix,WIFI,2026-10-12 00:30:00,0,0,-60,8\n",
        "52:00:00:00:00:31,no time,WIFI,,54.8,-31.4,-60,8\n",
    ]
    names = "MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"

    async def body(client, _receiver, _fake):
        listing = await _json(await client.get("/v1/data/observations?query=home"))
        marked = {"note": "", "review_status": "new", "map_excluded": True}
        number = listing["items"][0]["id"]
        await _json(await client.patch(f"/v1/data/observations/{number}", json=marked))
        file, headers = await _exported(client, "wigle")
        rows = [*csv.DictReader(file.decode().splitlines()[1:])]
        assert [row["FirstSeen"][-5:-3] for row in rows] == ["04", "03", "02"]
        assert (headers["X-Export-Rows"], headers["X-Export-Matched"]) == ("3", "4")
        # In the others the mark is a column, and where there was no fix there is no place.
        for fmt, matched in (("geojson", "16"), ("kml", "16"), ("json", "17"), ("csv", "17")):
            assert (await _exported(client, fmt))[1]["X-Export-Matched"] == matched

    _with_receiver(tmp_path, body, upload=(names + "".join(heard)).encode())


def test_what_is_not_in_a_file_takes_no_room_in_it(tmp_path, monkeypatch):
    """What devices send out is long, and in WiGLE's format and KML there is none of it."""
    monkeypatch.setattr(database_module, "MAX_EXPORT_TEXT", 20_000)
    names = "MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,advertisingData\n"
    line = "52:00:00:00:00:{:02X},tea,BLE,2026-10-12 00:00:{:02},54.8,-31.4,{}\n"
    upload = names + "".join(line.format(number, number, "ab" * 1000) for number in range(40))

    async def body(client, _receiver, _fake):
        rows = {fmt: (await _exported(client, fmt))[1]["X-Export-Rows"] for fmt in FORMATS}
        assert (rows["wigle"], rows["kml"]) == ("40", "40")
        assert int(rows["json"]) < 10

    _with_receiver(tmp_path, body, upload=upload.encode())


def test_an_export_holds_at_most_the_cap_and_reports_what_matched(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver_module, "MAX_EXPORT_ROWS", 2)

    async def body(client, receiver, _fake):
        response = await client.post(
            "/v1/data/export", json={"format": "csv", "profile": "share_safe"}
        )
        assert response.headers["X-Export-Rows"] == "2"
        assert response.headers["X-Export-Matched"] == "4"
        assert len(_rows(await response.read())) == 2
        (entry, *_rest) = await _audit(receiver)
        assert entry["details"]["matched"] == 4 and entry["details"]["rows"] == 2

    _with_receiver(tmp_path, body)


def test_an_export_is_refused_when_it_cannot_be_audited(tmp_path, monkeypatch):
    async def body(client, receiver, _fake):
        async def unwritten(*_args, **_kwargs):
            return False

        monkeypatch.setattr(receiver, "_audit", unwritten)
        await _refused(
            await client.post("/v1/data/export", json={"format": "csv", "profile": "share_safe"}),
            500,
            "audit_not_written",
        )

    _with_receiver(tmp_path, body)


@pytest.mark.parametrize(
    ("request_body", "code"),
    [
        ({"format": "xlsx", "profile": "share_safe"}, "invalid_format"),
        ({"profile": "share_safe"}, "invalid_format"),
        ({"format": "csv", "profile": "raw"}, "invalid_profile"),
        ({"format": "csv"}, "invalid_profile"),
        ({"format": "csv", "profile": "evidence"}, "confirmation_required"),
        ({"format": "csv", "profile": "evidence", "confirm": "yes"}, "confirmation_required"),
        (
            {**EVIDENCE, "coordinate_decimals": 2},
            "invalid_coordinate_decimals",
        ),
        ({**SHARE_SAFE, "confirm": "evidence"}, "unknown_field"),
        ({**SHARE_SAFE, "format": "wigle"}, "evidence_only"),
        ({"format": "wigle", "profile": "evidence"}, "confirmation_required"),
        ({**SHARE_SAFE, "coordinate_decimals": 3}, "invalid_coordinate_decimals"),
        ({**SHARE_SAFE, "coordinate_decimals": -1}, "invalid_coordinate_decimals"),
        ({**SHARE_SAFE, "coordinate_decimals": True}, "invalid_coordinate_decimals"),
        ({**SHARE_SAFE, "coordinate_decimals": "2"}, "invalid_coordinate_decimals"),
        ({**SHARE_SAFE, "filters": {"page": "2"}}, "invalid_filters"),
        ({**SHARE_SAFE, "filters": {"has_gps": 1}}, "invalid_filters"),
        ({**SHARE_SAFE, "filters": {"since": "yesterday"}}, "invalid_since"),
        ({"format": "csv", "profile": "share_safe", "limit": 5}, "unknown_field"),
    ],
)
def test_export_requests_are_checked(tmp_path, request_body, code):
    async def body(client, receiver, _fake):
        await _refused(await client.post("/v1/data/export", json=request_body), 400, code)
        # Nothing was handed out, so nothing was recorded as handed out.
        assert not [e for e in await _audit(receiver) if "export" in e["action"]]

    _with_receiver(tmp_path, body)


# -- lookup lists ------------------------------------------------------------------


def _add(client, name="Home rules", kind="classification_rules", url=RULES_URL, pin=None):
    return client.post(
        "/v1/data/lookups",
        json={
            "name": name,
            "kind": kind,
            "url": url,
            "expected_sha256": _sha(RULES) if pin is None else pin,
        },
        headers={ACTOR_HEADER: ACTOR},
    )


def test_a_pinned_list_is_fetched_stored_and_labels_new_uploads(tmp_path):
    async def body(client, receiver, fake):
        before = receiver.database.lookup_sha256
        added = await _json(await _add(client), 201)
        assert added["origin"] == "remote" and added["pinned"] is True
        assert added["sha256"] == _sha(RULES) and added["entry_count"] == 1
        assert "entries" not in added
        assert fake.fetched == [RULES_URL]
        assert receiver.database.lookup_sha256 != before

        listed = await _json(await client.get("/v1/data/lookups"))
        assert [item["origin"] for item in listed["items"]].count("built_in") == 4
        assert listed["items"][-1]["id"] == added["id"]

        signatures = await _json(await client.get("/v1/data/signatures"))
        first = signatures["rules"][0]
        assert first["id"] == "home-net" and first["origin"] == "Home rules"
        assert {rule["origin"] for rule in signatures["rules"][1:]} == {"built_in"}
        assert signatures["lookup_sha256"] == receiver.database.lookup_sha256
        assert signatures["entries"]["rules"] == signatures["rules_total"]

        # The stored copy is owner-only state.
        path = receiver.config.storage.data_dir / "lookup_lists.json"
        assert path.stat().st_mode & 0o077 == 0
        (entry, *_rest) = await _audit(receiver)
        assert entry["action"] == "lookup_list_added"
        assert entry["details"]["sha256"] == _sha(RULES)
        assert entry["details"]["url"] == RULES_URL and entry["details"]["actor"] == ACTOR

    _with_receiver(tmp_path, body)


def test_the_new_rule_labels_the_next_upload_not_the_old_ones(tmp_path):
    async def body(client, receiver, _fake):
        await _json(await _add(client), 201)
        _source_id, token = await receiver.add_source("Node South")
        await receiver.accept(
            token=token,
            source=receiver.authenticate(token),
            payload=UPLOAD.replace(b"2026-10-12", b"2026-10-13"),
            content_type="text/csv",
            idempotency_key=None,
        )
        listing = await _json(await client.get("/v1/data/observations?query=home-of-jo"))
        # Newest first: the second upload has the new label, the first keeps its own.
        newer, older = (item["detection_category"] for item in listing["items"])
        assert newer == "HOME_NETWORK" and older != "HOME_NETWORK"
        sets = (await _json(await client.get("/v1/data/signatures")))["lookup_sets"]
        assert len(sets) == 2 and sets[-1]["current"] is True

    _with_receiver(tmp_path, body)


def test_a_document_that_is_not_the_pinned_one_is_refused_and_nothing_changes(tmp_path):
    async def body(client, receiver, fake):
        before = receiver.database.lookup_sha256
        await _refused(await _add(client, pin="0" * 64), 409, "lookup_pin_mismatch")
        assert fake.fetched == [RULES_URL]
        assert receiver.database.lookup_sha256 == before
        assert len((await _json(await client.get("/v1/data/lookups")))["items"]) == 4
        assert not (receiver.config.storage.data_dir / "lookup_lists.json").exists()

    _with_receiver(tmp_path, body)


@pytest.mark.parametrize(
    ("fields", "status", "code"),
    [
        ({"url": "https://example.com/rules.json"}, 400, "invalid_lookup_url"),
        ({"url": "http://raw.githubusercontent.com/a/b/main/r.json"}, 400, "invalid_lookup_url"),
        ({"url": "https://raw.githubusercontent.com:8443/a/b/r.json"}, 400, "invalid_lookup_url"),
        ({"url": "https://user@raw.githubusercontent.com/a/b/r.json"}, 400, "invalid_lookup_url"),
        ({"url": 5}, 400, "invalid_lookup_url"),
        ({"pin": ""}, 400, "lookup_pin_required"),
        ({"pin": "zz" * 32}, 400, "invalid_lookup_sha256"),
        ({"pin": "ab" * 31}, 400, "invalid_lookup_sha256"),
        ({"kind": "anything"}, 400, "invalid_lookup_kind"),
        ({"name": " "}, 400, "invalid_name"),
        ({"name": "x" * 65}, 400, "invalid_name"),
    ],
)
def test_a_new_list_is_checked_before_anything_is_fetched(tmp_path, fields, status, code):
    async def body(client, _receiver, fake):
        await _refused(await _add(client, **fields), status, code)
        assert fake.fetched == []

    _with_receiver(tmp_path, body, upload=b"")


@pytest.mark.parametrize("document", [b"<html>not json</html>", b"9" * 5000, b"[" * 100_000])
def test_a_document_that_is_not_a_list_of_its_kind_is_refused(tmp_path, document):
    fake = FakeWeb({RULES_URL: document, OUI_URL: RULES})

    async def body(client, _receiver, _fake):
        await _refused(await _add(client, pin=_sha(document)), 422, "invalid_lookup_payload")
        # A rules document is not an OUI list.
        await _refused(
            await _add(client, kind="ieee_oui", url=OUI_URL, pin=_sha(RULES)),
            422,
            "invalid_lookup_payload",
        )

    _with_receiver(tmp_path, body, web_=fake, upload=b"")


def test_duplicates_and_the_limit_are_refused_before_a_fetch(tmp_path, monkeypatch):
    monkeypatch.setattr(lookups, "MAX_LOOKUP_LISTS", 2)

    async def body(client, _receiver, fake):
        await _json(await _add(client), 201)
        await _refused(await _add(client, name="HOME RULES", url=OUI_URL), 409, "lookup_name_taken")
        await _refused(await _add(client, name="Again"), 409, "lookup_already_added")
        await _json(
            await _add(client, name="Vendors", kind="ieee_oui", url=OUI_URL, pin=_sha(OUI)), 201
        )
        await _refused(await _add(client, name="Third", url=OUI_URL), 409, "lookup_limit")
        assert fake.fetched == [RULES_URL, OUI_URL]

    _with_receiver(tmp_path, body, upload=b"")


def test_a_fetch_failure_is_reported_and_changes_nothing(tmp_path):
    async def body(client, receiver, fake):
        fake.fail = AdminError(502, "lookup_fetch_failed")
        before = receiver.database.lookup_sha256
        await _refused(await _add(client), 502, "lookup_fetch_failed")
        assert receiver.database.lookup_sha256 == before

    _with_receiver(tmp_path, body, upload=b"")


def test_a_list_moves_to_a_new_version_only_under_a_new_pin(tmp_path):
    async def body(client, receiver, fake):
        added = await _json(await _add(client), 201)
        list_id = added["id"]
        fake.documents[RULES_URL] = RULES_V2
        # The old pin no longer matches what is published: refused, old kept.
        await _refused(
            await client.put(f"/v1/data/lookups/{list_id}", json={"expected_sha256": _sha(RULES)}),
            409,
            "lookup_pin_mismatch",
        )
        assert receiver.database.rules[0]["id"] == "home-net"
        await _refused(
            await client.put(f"/v1/data/lookups/{list_id}", json={}), 400, "missing_field"
        )
        updated = await _json(
            await client.put(
                f"/v1/data/lookups/{list_id}", json={"expected_sha256": _sha(RULES_V2).upper()}
            )
        )
        assert updated["sha256"] == _sha(RULES_V2) and updated["id"] == list_id
        assert receiver.database.rules[0]["id"] == "home-net-2"
        (entry, *_rest) = await _audit(receiver)
        assert entry["action"] == "lookup_list_updated"
        assert entry["details"]["previous_sha256"] == _sha(RULES)
        await _refused(
            await client.put(f"/v1/data/lookups/{'f' * 32}", json={"expected_sha256": "ab" * 32}),
            404,
            "lookup_not_found",
        )
        await _refused(
            await client.put("/v1/data/lookups/nope", json={"expected_sha256": "ab" * 32}),
            404,
            "lookup_not_found",
        )

    _with_receiver(tmp_path, body, upload=b"")


def test_a_list_is_removed_only_when_its_id_is_confirmed(tmp_path):
    async def body(client, receiver, _fake):
        before = receiver.database.lookup_sha256
        added = await _json(await _add(client), 201)
        list_id = added["id"]
        await _refused(
            await client.delete(f"/v1/data/lookups/{list_id}", json={"confirm": "yes"}),
            400,
            "confirmation_required",
        )
        await _json(await client.delete(f"/v1/data/lookups/{list_id}", json={"confirm": list_id}))
        assert receiver.database.lookup_sha256 == before
        assert len((await _json(await client.get("/v1/data/lookups")))["items"]) == 4
        (entry, *_rest) = await _audit(receiver)
        assert entry["action"] == "lookup_list_removed" and entry["target_id"] == list_id
        await _refused(
            await client.delete(f"/v1/data/lookups/{list_id}", json={"confirm": list_id}),
            404,
            "lookup_not_found",
        )

    _with_receiver(tmp_path, body, upload=b"")


def test_stored_lists_are_used_again_after_a_restart_and_checked_first(tmp_path):
    config = make_config(tmp_path)

    async def scenario():
        first = Receiver(config, fetch=FakeWeb())
        await first.start()
        client = TestClient(TestServer(build_admin_app(first)))
        await client.start_server()
        try:
            await _json(await _add(client), 201)
            labelled_with = first.database.lookup_sha256
        finally:
            await client.close()
            await first.stop()

        second = Receiver(config)
        await second.start()
        try:
            assert second.database.lookup_sha256 == labelled_with
            assert second.database.rules[0]["id"] == "home-net"
        finally:
            await second.stop()

        # A stored list whose recorded digest is not its pin is not used.
        path = config.storage.data_dir / "lookup_lists.json"
        stored = json.loads(path.read_text())
        stored["items"][0]["sha256"] = "0" * 64
        path.write_text(json.dumps(stored))
        third = Receiver(config)
        await third.start()
        try:
            assert third.database.rules[0]["id"] != "home-net"
            assert len(await third.lookup_lists()) == 4
        finally:
            await third.stop()

    run(scenario())


def test_an_unreadable_store_is_reported_and_never_overwritten(tmp_path):
    config = make_config(tmp_path)
    config.storage.data_dir.mkdir(parents=True, mode=0o700)
    path = config.storage.data_dir / "lookup_lists.json"
    path.write_text("{not json")

    async def scenario():
        receiver = Receiver(config, fetch=FakeWeb())
        # Starts, labelling with the packaged lists.
        await receiver.start()
        client = TestClient(TestServer(build_admin_app(receiver)))
        await client.start_server()
        try:
            await _refused(await client.get("/v1/data/lookups"), 500, "lookups_unreadable")
            await _refused(await _add(client), 500, "lookups_unreadable")
        finally:
            await client.close()
            await receiver.stop()

    run(scenario())
    assert path.read_text() == "{not json"


def test_signatures_list_the_built_in_rules_and_the_lookup_history(tmp_path):
    async def body(client, receiver, _fake):
        result = await _json(await client.get("/v1/data/signatures"))
        assert result["rules_total"] == len(receiver.database.rules) == len(result["rules"])
        assert {rule["origin"] for rule in result["rules"]} == {"built_in"}
        for rule in result["rules"]:
            assert set(rule) == {"id", "technology", "category", "confidence", "match", "origin"}
            for match in rule["match"]:
                assert set(match) <= {"field", "operator", "value"}
        (only,) = result["lookup_sets"]
        assert only["current"] is True and only["sha256"] == result["lookup_sha256"]
        await _refused(await client.get("/v1/data/signatures?x=1"), 400, "unknown_filter")

    _with_receiver(tmp_path, body)


def test_signatures_are_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(receiver_module, "MAX_SIGNATURES_SHOWN", 1)

    async def body(client, receiver, _fake):
        result = await _json(await client.get("/v1/data/signatures"))
        assert len(result["rules"]) == 1 and result["rules_total"] == len(receiver.database.rules)

    _with_receiver(tmp_path, body, upload=b"")


# -- the fetcher, against a local TLS server under the real host name ----------------


class _Pinned(AbstractResolver):
    """Resolves every name to this host's test server."""

    def __init__(self, port: int) -> None:
        self._port = port

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET):
        return [
            {
                "hostname": host,
                "host": "127.0.0.1",
                "port": self._port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": socket.AI_NUMERICHOST,
            }
        ]

    async def close(self) -> None:
        return None


def _certificate(directory: Path) -> tuple[Path, Path]:
    certificate, key = directory / "gh.crt", directory / "gh.key"
    subprocess.run(
        [
            shutil.which("openssl") or "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=raw.githubusercontent.com",
            "-addext",
            "subjectAltName=DNS:raw.githubusercontent.com",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
    )
    return certificate, key


def _fetch_against(tmp_path, handler, *, trust: bool = True):
    certificate, key = _certificate(tmp_path)

    async def scenario():
        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        server_tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        server_tls.load_cert_chain(certificate, key)
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_tls)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        client_tls = (
            ssl.create_default_context(cafile=str(certificate))
            if trust
            else ssl.create_default_context()
        )
        try:
            connector = aiohttp.TCPConnector(resolver=_Pinned(port))
            return await lookups.fetch_document(RULES_URL, connector=connector, ssl=client_tls)
        finally:
            await runner.cleanup()

    return run(scenario())


openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs the openssl command")


@openssl
def test_the_fetcher_returns_the_document(tmp_path):
    async def handler(_request):
        return web.Response(body=RULES, content_type="application/json")

    assert _fetch_against(tmp_path, handler) == RULES


@openssl
def test_the_fetcher_follows_no_redirect(tmp_path):
    async def handler(request):
        if request.path.endswith("rules.json"):
            raise web.HTTPFound("/elsewhere.json")
        return web.Response(body=RULES)  # pragma: no cover - never reached

    with pytest.raises(AdminError) as caught:
        _fetch_against(tmp_path, handler)
    assert caught.value.code == "lookup_fetch_failed"


@openssl
def test_the_fetcher_refuses_an_error_status(tmp_path):
    async def handler(_request):
        raise web.HTTPNotFound()

    with pytest.raises(AdminError) as caught:
        _fetch_against(tmp_path, handler)
    assert caught.value.code == "lookup_fetch_failed"


@openssl
def test_the_fetcher_stops_at_four_mebibytes_declared_or_not(tmp_path, monkeypatch):
    monkeypatch.setattr(lookups, "MAX_LOOKUP_BYTES", 1000)

    async def declared(_request):
        return web.Response(body=b"x" * 1001)

    async def chunked(request):
        response = web.StreamResponse()
        response.enable_chunked_encoding()
        await response.prepare(request)
        for _ in range(20):
            await response.write(b"y" * 100)
        await response.write_eof()
        return response

    for handler in (declared, chunked):
        with pytest.raises(AdminError) as caught:
            _fetch_against(tmp_path, handler)
        assert caught.value.code == "lookup_too_large"


@openssl
def test_the_fetcher_checks_the_certificate(tmp_path):
    async def handler(_request):
        return web.Response(body=RULES)  # pragma: no cover - the handshake fails first

    with pytest.raises(AdminError) as caught:
        _fetch_against(tmp_path, handler, trust=False)
    assert caught.value.code == "lookup_fetch_failed"


def test_the_shipped_defaults_are_unchanged():
    # The store's limits are the core module's; nothing here widens them.
    assert lookups.MAX_LOOKUP_LISTS == lookup_lists.MAX_LOOKUP_LISTS == 16
    assert lookups.MAX_LOOKUP_BYTES == lookup_lists.MAX_LOOKUP_BYTES == 4 * 1024 * 1024
