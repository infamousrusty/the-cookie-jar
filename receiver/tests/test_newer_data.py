"""An index or a state file that a newer release wrote is read at most, never written.

Each file names the version of its format. The tests compare the bytes on the disk
before a start and after a stop, with everything tried in between that would
change them: uploads, retention and the administrator's requests.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from service_helpers import CSV_UPLOAD, INGEST_PATH, bearer, make_config, run

from wardrive_receiver.database import DB_SCHEMA_VERSION, NewerIndexError, WardriveDatabase
from wardrive_receiver.security import STORE_VERSION
from wardrive_receiver.service import lookups, searches
from wardrive_receiver.service.admin import build_admin_app
from wardrive_receiver.service.errors import NEWER_DATA
from wardrive_receiver.service.ingest import build_ingest_app
from wardrive_receiver.service.receiver import IngestRejected, Receiver

REFUSED = (503, {"error": NEWER_DATA.code})
NODE = "roof"
SEARCH = {"name": "Strong", "filters": {"min_rssi": "-60"}}


async def _with(config, body):
    receiver = Receiver(config, fetch=_no_fetch)
    await receiver.start()
    clients = [
        TestClient(TestServer(app))
        for app in (build_ingest_app(receiver, config.ingest), build_admin_app(receiver))
    ]
    for client in clients:
        await client.start_server()
    try:
        return await body(*clients, receiver)
    finally:
        for client in clients:
            await client.close()
        await receiver.stop()


async def _no_fetch(url: str) -> bytes:
    raise AssertionError("nothing may be fetched for a list that cannot be stored")


async def _ask(client, method: str, path: str, **kwargs):
    async with client.request(method, path, **kwargs) as response:
        return response.status, await response.json()


async def _upload(client, token: str, key: str = "one"):
    headers = {**bearer(token), "Content-Type": "text/csv", "Idempotency-Key": key}
    return await _ask(client, "POST", INGEST_PATH, data=CSV_UPLOAD, headers=headers)


def _stored(config) -> tuple[str, str]:
    """A receiver's data with a node, an upload and a saved search. (Node, token)"""

    async def body(ingest, admin, receiver):
        source_id, token = await receiver.add_source(NODE)
        assert (await _upload(ingest, token))[0] == 200
        assert (await _ask(admin, "POST", "/v1/data/searches", json=SEARCH))[0] == 201
        return source_id, token

    return run(_with(config, body))


def _files(root: Path) -> dict[str, str]:
    """Every file and its digest. Reading an index leaves an empty log beside it."""
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file()
        and not path.name.endswith("-shm")
        and not (path.name.endswith("-wal") and not path.stat().st_size)
    }


def _set_version(index: Path, version: int) -> None:
    with sqlite3.connect(index) as db:
        db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(version),))
    db.close()


def _version(index: Path) -> int:
    with sqlite3.connect(index) as db:
        row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    db.close()
    return int(row[0])


# -- the index -----------------------------------------------------------------

# What an administrator may still ask for: none of it is in the index.
_NOT_IN_THE_INDEX = {
    ("GET", "/v1/status"),
    ("GET", "/v1/diagnostics"),
    ("GET", "/v1/sources"),
    ("GET", "/v1/data/lookups"),
    ("GET", "/v1/data/searches"),
    ("POST", "/v1/data/searches"),
    ("PUT", "/v1/data/searches/{search_id}"),
    ("DELETE", "/v1/data/searches/{search_id}"),
    ("POST", "/v1/events/first-seen/take"),
    ("POST", "/v1/backup/begin"),
    ("POST", "/v1/backup/end"),
    ("GET", "/v1/data/rebuild"),
}
_AREA = {"south": "54", "west": "-2", "north": "55", "east": "-1"}
_PIN = {"expected_sha256": "3" * 64}
_LIST = {
    "name": "Other",
    "kind": "ieee_oui",
    "url": "https://raw.githubusercontent.com/example/lists/main/oui.json",
    **_PIN,
}
# Requests that need more than their address to be understood.
_PARAMS = {
    "/v1/data/devices/profile": {"technology": "WIFI", "address": "AA:BB:CC:DD:EE:FF"},
    "/v1/data/map/view": {**_AREA, "zoom": "12"},
    "/v1/data/map/tracks": _AREA,
}
_BODIES = {
    ("POST", "/v1/sources"): {"name": "two"},
    ("PATCH", "/v1/sources/{source_id}"): {"enabled": False},
    ("DELETE", "/v1/data/uploads/{upload_id}"): {"confirm": "a" * 32},
    ("POST", "/v1/data/rebuild"): {"confirm": "rebuild"},
    ("PATCH", "/v1/data/observations/{observation_id}"): {
        "note": "",
        "review_status": "reviewed",
        "map_excluded": False,
    },
    ("POST", "/v1/data/export"): {"format": "csv", "profile": "share_safe"},
    ("POST", "/v1/data/lookups"): _LIST,
    ("PUT", "/v1/data/lookups/{list_id}"): _PIN,
    ("DELETE", "/v1/data/lookups/{list_id}"): {"confirm": "a" * 32},
}


def _administration(app, source_id: str):
    """Every request of the administrator's side, but those above."""
    ids = {"source_id": source_id, "observation_id": "1"}
    ids.update(dict.fromkeys(("upload_id", "list_id"), "a" * 32))
    for route in app.router.routes():
        path = route.resource.canonical
        asked = (route.method, path)
        if route.method == "HEAD" or asked in _NOT_IN_THE_INDEX:
            continue
        yield route.method, path.format(**ids), _PARAMS.get(path), _BODIES.get(asked)


def test_a_newer_index_is_left_as_it_is_and_refuses_what_needs_it(tmp_path, caplog):
    config = make_config(tmp_path)
    data = config.storage.data_dir
    source_id, token = _stored(config)
    _set_version(data / "wardrive.sqlite3", 99)
    # What an ordinary start clears away: here nobody knows what it is.
    (data / "archive" / "staging" / "left").mkdir()
    (data / "archive" / "staging" / "left" / "part").write_bytes(b"x")
    before = _files(data)

    async def body(ingest, admin, receiver):
        assert await _upload(ingest, token, "two") == REFUSED
        async with ingest.get(INGEST_PATH, headers=bearer(token)) as check:
            assert (check.status, await check.json()) == REFUSED
            assert check.headers["Retry-After"] == "3600"
        # Only a node that gives its token is told.
        assert (await _upload(ingest, "x" * 43, "two"))[0] == 401

        for method, path, params, sent in _administration(admin.app, source_id):
            answer = await _ask(admin, method, path, params=params, json=sent)
            assert answer == REFUSED, (method, path)

        status = (await _ask(admin, "GET", "/v1/status"))[1]
        assert status["newer"] == {"index": {"found": 99, "known": DB_SCHEMA_VERSION}}
        assert status["uploads"] is None and status["sources"] == 1
        assert status["archive_bytes"] > 0
        listed = (await _ask(admin, "GET", "/v1/sources"))[1]["sources"]
        assert [node["name"] for node in listed] == [NODE]
        document = (await _ask(admin, "GET", "/v1/diagnostics"))[1]
        assert document["newer_data"] == {"index": 99, "nodes": 0, "searches": 0, "lookups": 0}
        assert "index" in document["unavailable"] and document["audited"] is False
        assert document["files"]["index_bytes"] > 0

    run(_with(config, body))
    assert _files(data) == before
    said = " ".join(record.getMessage() for record in caplog.records if record.levelname == "ERROR")
    assert f"part=index version=99 newest_known={DB_SCHEMA_VERSION}" in said
    assert "every upload is refused" in said


def test_the_release_that_wrote_it_goes_on_where_it_was(tmp_path):
    config = make_config(tmp_path)
    index = config.storage.data_dir / "wardrive.sqlite3"
    _source, token = _stored(config)
    _set_version(index, DB_SCHEMA_VERSION + 1)

    async def refused(ingest, _admin, _receiver):
        return await _upload(ingest, token, "two")

    assert run(_with(config, refused)) == REFUSED
    _set_version(index, DB_SCHEMA_VERSION)  # What the newer release would find.

    async def body(ingest, admin, _receiver):
        assert (await _upload(ingest, token, "two"))[0] == 200
        return (await _ask(admin, "GET", "/v1/status"))[1]

    status = run(_with(config, body))
    assert status["uploads"] == 2 and status["newer"] == {}


def test_a_newer_index_that_was_not_closed_keeps_its_log(tmp_path):
    """After a crash the version can be in the write-ahead log alone."""
    config = make_config(tmp_path)
    data = config.storage.data_dir
    _stored(config)
    index = data / "wardrive.sqlite3"
    copy = tmp_path / "crashed"
    copy.mkdir()
    db = sqlite3.connect(index)
    db.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    db.commit()
    for name in (index.name, f"{index.name}-wal"):
        shutil.copy(data / name, copy / name)
    db.close()

    crashed = WardriveDatabase(copy / index.name)
    before = _files(copy)
    assert f"{index.name}-wal" in before
    with pytest.raises(NewerIndexError) as refusal:
        crashed.initialize_sync()
    assert refusal.value.found == 99
    assert _files(copy) == before


def test_an_index_with_half_a_transaction_in_its_journal_still_opens(tmp_path):
    """The one kind of file that cannot be read without a write."""
    path = tmp_path / "wardrive.sqlite3"
    whole, half = tmp_path / "whole.sqlite3", tmp_path / "data" / path.name
    half.parent.mkdir()
    db = sqlite3.connect(whole, isolation_level=None)
    db.execute("PRAGMA cache_size=1")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("INSERT INTO meta VALUES('schema_version','8')")
    db.execute("BEGIN")
    db.executemany("INSERT INTO meta VALUES(?,?)", ((str(n), "x" * 200) for n in range(3000)))
    shutil.copy(whole, half)
    shutil.copy(f"{whole}-journal", f"{half}-journal")
    db.execute("ROLLBACK")
    db.close()

    WardriveDatabase(half).initialize_sync()
    assert _version(half) == DB_SCHEMA_VERSION
    with sqlite3.connect(half) as opened:
        assert opened.execute("SELECT count(*) FROM meta").fetchone() == (1,)
    opened.close()


# What each version added to the tables, as far as the upgrade in ``database.py``
# tells: an older index is made by taking it away again.
_ADDED = {
    9: ["lookup_set_id"],
    8: [
        *("technology", "classification_confidence", "classification_rule_id"),
        *("classification_evidence", "vendor_name", "vendor_prefix", "vendor_registry"),
        *("address_flags", "bluetooth_company_id", "bluetooth_company_name"),
        *("service_uuid_names", "mcc", "mnc", "lac", "tac", "cell_id", "enodeb_id", "nci"),
        *("pci", "band", "network_generation", "rsrp", "rsrq", "sinr", "advertising_data"),
    ],
    6: ["signature_code", "signature_profile", "sf_flags", "spam_hint"],
    5: ["source_collection", "node_mac", "serial", "method", "detection_category"],
}


def _make_older(index: Path, version: int) -> None:
    db = sqlite3.connect(index)
    for (name,) in db.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
    ).fetchall():
        db.execute(f"DROP INDEX {name}")
    for added, columns in _ADDED.items():
        if version < added:
            for column in columns:
                db.execute(f"ALTER TABLE observations DROP COLUMN {column}")
    if version < 9:
        db.execute("DROP TABLE lookup_sets")
    db.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(version),))
    db.commit()
    db.close()


@pytest.mark.parametrize("version", range(1, DB_SCHEMA_VERSION))
def test_every_older_index_is_brought_up_to_date_once(tmp_path, version):
    config = make_config(tmp_path)
    index = config.storage.data_dir / "wardrive.sqlite3"
    _source, token = _stored(config)
    _make_older(index, version)

    async def body(ingest, admin, _receiver):
        assert (await _upload(ingest, token, "two"))[0] == 200
        rows = (await _ask(admin, "GET", "/v1/data/observations"))[1]
        return (await _ask(admin, "GET", "/v1/status"))[1], rows["total"]

    status, rows = run(_with(config, body))
    assert (status["uploads"], rows, status["newer"]) == (2, 4, {})
    assert _version(index) == DB_SCHEMA_VERSION


def test_a_start_with_the_present_version_changes_nothing(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    data = config.storage.data_dir
    _stored(config)
    changes = []

    class Counted(sqlite3.Connection):
        def close(self) -> None:
            changes.append(self.total_changes)
            super().close()

    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, factory=Counted, **k))
    before = _files(data)

    async def nothing(*_args):
        return None

    run(_with(config, nothing))
    assert changes and not any(changes)
    assert _files(data) == before


@pytest.mark.parametrize("with_meta", [False, True])
def test_an_index_whose_first_start_was_cut_off_is_made(tmp_path, with_meta):
    """The file is there from the first moment, its version from the last."""
    path = tmp_path / "wardrive.sqlite3"
    db = sqlite3.connect(path)
    if with_meta:
        db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.close()
    path.touch()
    WardriveDatabase(path).initialize_sync()
    assert _version(path) == DB_SCHEMA_VERSION


def test_an_index_that_cannot_be_read_is_not_written_either(tmp_path):
    """Closing a connection that may write folds the write-ahead log into the file."""
    data, copy = tmp_path / "data", tmp_path / "crashed"
    data.mkdir()
    copy.mkdir()
    index = data / "wardrive.sqlite3"
    db = sqlite3.connect(index)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, another TEXT NOT NULL)")
    db.commit()
    for name in (index.name, f"{index.name}-wal"):
        shutil.copy(data / name, copy / name)
    db.close()
    before = _files(copy)
    assert f"{index.name}-wal" in before
    with pytest.raises(sqlite3.OperationalError, match="value"):
        WardriveDatabase(copy / index.name).initialize_sync()
    assert _files(copy) == before


# -- the state files -----------------------------------------------------------

_PARTS = ("index", "nodes", "searches", "lookups")


@pytest.mark.parametrize(
    ("part", "name", "key", "known"),
    [
        ("nodes", "sources.json", "schema_version", STORE_VERSION),
        ("searches", "saved_searches.json", "version", searches.FILE_VERSION),
        ("lookups", "lookup_lists.json", "version", lookups.FILE_VERSION),
    ],
)
def test_a_newer_state_file_is_shown_and_left_as_it_is(tmp_path, caplog, part, name, key, known):
    config = make_config(tmp_path)
    path = config.storage.data_dir / name
    source_id, token = _stored(config)
    vendors = [{"prefix": "102030", "bits": 24, "vendor": "Example"}]
    mine = {**_LIST, "id": "1" * 32, "name": "Mine", "sha256": _PIN["expected_sha256"]}
    kept = {"items": [{**mine, "enabled": True, "entries": vendors}]}
    if path.exists():
        kept = json.loads(path.read_text())
    path.write_text(json.dumps({**kept, key: known + 1, "of a later release": ["kept"]}))
    before = path.read_bytes()

    async def body(ingest, admin, receiver):
        search = (await _ask(admin, "GET", "/v1/data/searches"))[1]["items"]
        assert [item["name"] for item in search] == ["Strong"]
        listed = (await _ask(admin, "GET", "/v1/data/lookups"))[1]["items"]
        assert [i["name"] for i in listed if i["origin"] == "remote"] == (
            ["Mine"] if part == "lookups" else []
        )
        nodes = (await _ask(admin, "GET", "/v1/sources"))[1]["sources"]
        assert [node["source_id"] for node in nodes] == [source_id]

        node, saved = f"/v1/sources/{source_id}", f"/v1/data/searches/{search[0]['id']}"
        lookup = f"/v1/data/lookups/{'1' * 32}"
        changes = {
            "nodes": [
                ("POST", "/v1/sources", {"name": "two"}),
                ("PATCH", node, {"quota_per_hour": 5}),
                ("POST", f"{node}/rotate", None),
                ("DELETE", node, None),
            ],
            "searches": [
                ("POST", "/v1/data/searches", {**SEARCH, "name": "Other"}),
                ("PUT", saved, SEARCH),
                ("DELETE", saved, None),
            ],
            "lookups": [
                ("POST", "/v1/data/lookups", _LIST),
                ("PUT", lookup, _PIN),
                ("DELETE", lookup, {"confirm": "1" * 32}),
            ],
        }[part]
        for method, url, sent in changes:
            assert await _ask(admin, method, url, json=sent) == REFUSED, (method, url)
        assert path.read_bytes() == before

        # A list from a later release still names the makers.
        if part == "lookups":
            assert (await _upload(ingest, token, "three"))[0] == 200
            seen = (await _ask(admin, "GET", "/v1/data/observations"))[1]["items"]
            assert "Example" in [item["vendor_name"] for item in seen]
        document = (await _ask(admin, "GET", "/v1/diagnostics"))[1]
        assert document["newer_data"] == {**dict.fromkeys(_PARTS, 0), part: known + 1}
        # An upload is counted against its node's quota in the node file.
        answer = await _upload(ingest, token, "two")
        assert answer == REFUSED if part == "nodes" else answer[0] == 200
        # The index is this release's own, so retention goes on.
        assert (await _ask(admin, "POST", "/v1/retention/run"))[0] == 200
        return (await _ask(admin, "GET", "/v1/status"))[1]

    status = run(_with(config, body))
    assert status["newer"] == {part: {"found": known + 1, "known": known}}
    assert path.read_bytes() == before
    assert f"part={part} version={known + 1} newest_known={known}" in caplog.text


def test_a_node_that_this_release_cannot_find_is_not_turned_away_for_good(tmp_path):
    """A later release can store a token in another way: its node keeps the file, and
    is not locked out."""
    config = make_config(tmp_path)
    path = config.storage.data_dir / "sources.json"
    _source, token = _stored(config)
    kept = json.loads(path.read_text())
    for node in kept["sources"].values():
        node["token_hash"] = f"of-another-kind:{node['token_hash']}"
    path.write_text(json.dumps({**kept, "schema_version": STORE_VERSION + 1}))

    async def body(ingest, admin, _receiver):
        assert (await _ask(admin, "GET", "/v1/sources"))[1]["sources"] == []
        for _ in range(50):  # more than the failures that lock a peer out
            assert await _upload(ingest, token) == REFUSED
        # Who gives no token is nobody's node.
        assert (await _ask(ingest, "POST", INGEST_PATH, data=CSV_UPLOAD))[0] == 401

    run(_with(config, body))


def test_every_part_that_is_newer_is_named(tmp_path):
    config = make_config(tmp_path)
    data = config.storage.data_dir
    _stored(config)
    _set_version(data / "wardrive.sqlite3", 99)
    path = data / "saved_searches.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "version": 99}))

    async def body(_ingest, admin, _receiver):
        return (await _ask(admin, "GET", "/v1/status"))[1]["newer"]

    assert set(run(_with(config, body))) == {"index", "searches"}


def test_a_node_file_that_no_upload_can_be_counted_in_is_never_written(tmp_path):
    """The second lock: the count itself refuses, whatever let the request in."""
    config = make_config(tmp_path)
    path = config.storage.data_dir / "sources.json"
    _source, token = _stored(config)
    path.write_text(json.dumps({**json.loads(path.read_text()), "schema_version": 2}))
    before = path.read_bytes()

    async def body(_ingest, _admin, receiver):
        with pytest.raises(IngestRejected, match=NEWER_DATA.code):
            await receiver.consume_quota(receiver.authenticate(token))

    run(_with(config, body))
    assert path.read_bytes() == before
