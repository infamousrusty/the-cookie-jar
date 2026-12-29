"""What people wrote on an upload lies beside it, and is there again with every new index."""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import stat
import threading
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from service_helpers import make_config, run

from wardrive_receiver import files as files_module
from wardrive_receiver import notes
from wardrive_receiver.database import WardriveDatabase
from wardrive_receiver.notes import ANNOTATED_SQL, Finder
from wardrive_receiver.schema import INDEXES
from wardrive_receiver.service import receiver as receiver_module
from wardrive_receiver.service import room
from wardrive_receiver.service.errors import NOT_ENOUGH_DISK_SPACE, AdminError, Unavailable
from wardrive_receiver.service.receiver import Receiver
from wardrive_receiver.service.state import StateError

NAMES = ("One", "Two", "Three")
CSV = "\n".join(
    [
        "MAC,SSID,Type,CurrentLatitude,CurrentLongitude",
        *(f"02:00:00:00:00:0{n},{name},WIFI,54.5,-31.1" for n, name in enumerate(NAMES, 1)),
        ",Hidden,WIFI,54.5,-31.1",
    ]
).encode()
JSON = json.dumps(
    [{"bssid": f"02:00:00:00:01:0{n}", "ssid": name} for n, name in enumerate(NAMES, 1)]
).encode()
NOTHING = {"note": "", "review_status": "new", "map_excluded": False}


async def _with(config, body):
    receiver = Receiver(config)
    await receiver.start()
    try:
        return await body(receiver)
    finally:
        await receiver.stop()


async def _send(receiver, payload=CSV, key="one") -> str:
    _, token = await receiver.add_source(f"Example node {key}")
    result = await receiver.accept(
        token=token,
        source=receiver.authenticate(token),
        payload=payload,
        content_type="application/json" if payload is JSON else "text/csv",
        idempotency_key=key,
    )
    return result.upload_id


def _index(config) -> Path:
    return config.storage.data_dir / "wardrive.sqlite3"


def _forget_index(config) -> None:
    for path in config.storage.data_dir.glob("wardrive.sqlite3*"):
        path.unlink()


def _in_index(config) -> dict[str, tuple]:
    query = f"SELECT ssid,review_status,note,map_excluded FROM observations WHERE {ANNOTATED_SQL}"
    with closing(sqlite3.connect(_index(config))) as db:
        return {name: tuple(said) for name, *said in db.execute(query)}


def _folder(config, upload_id: str) -> Path:
    [folder] = (config.storage.data_dir / "archive").glob(f"incoming/*/{upload_id}")
    return folder


def _on_disk(folder: Path) -> list[dict]:
    return json.loads((folder / notes.FILE).read_text())["observations"]


def _said(folder: Path) -> dict[int, str]:
    return {item["row"]: item["note"] for item in _on_disk(folder)}


async def _nothing(receiver) -> None:
    """Start, and look the index over: after that it says whether the files have it all."""
    await receiver._looking
    assert receiver.refusal is None


async def _anew(receiver) -> dict:
    """Make the index anew, and say how that went."""
    await receiver.rebuild()
    await receiver._rebuilding
    about = await receiver.about_rebuild()
    assert about["state"] == "done"
    return about


def _write_in_index(config, *statements: str) -> None:
    with closing(sqlite3.connect(_index(config))) as db:
        for statement in statements:
            db.execute(statement)
        db.commit()


# -- the file ------------------------------------------------------------------


def test_a_note_is_in_the_file_before_anybody_hears_that_it_is_kept(tmp_path):
    config = make_config(tmp_path)

    async def body(receiver):
        upload_id = await _send(receiver)
        folder = _folder(config, upload_id)
        assert not (folder / notes.FILE).exists()
        before = receiver.archive_bytes

        assert await receiver.annotate(2, note="Café", review_status="new", map_excluded=False)
        assert await receiver.annotate(4, note="", review_status="ignored", map_excluded=True)
        path = folder / notes.FILE
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert _on_disk(folder) == [
            {
                "row": 2,
                "line": 3,
                "mac": "02:00:00:00:00:02",
                "review_status": "new",
                "note": "Café",
                "map_excluded": False,
            },
            {
                "row": 4,
                "line": 5,
                "mac": None,
                "review_status": "ignored",
                "note": "",
                "map_excluded": True,
            },
        ]
        # It counts against the limit of the storage like the upload itself.
        assert receiver.archive_bytes == before + path.stat().st_size
        assert receiver.archive_bytes == receiver._archive.size_bytes_sync()

        # Nothing is written on it any more, so there is nothing to keep.
        for number in (2, 4):
            assert await receiver.annotate(number, **NOTHING)
        assert not path.exists()
        assert receiver.archive_bytes == before
        assert not await receiver.annotate(99, **{**NOTHING, "note": "nobody"})

    run(_with(config, body))


def test_a_deleted_upload_takes_its_notes_along(tmp_path):
    config = make_config(tmp_path)

    async def body(receiver):
        by_hand, by_time = await _send(receiver), await _send(receiver, JSON, "two")
        for number in (1, 5):
            await receiver.annotate(number, **{**NOTHING, "note": "a secret of somebody's"})
        assert await receiver.delete_upload(by_hand)
        with receiver.database._connect() as db:
            db.execute("UPDATE uploads SET received_at='2020-01-01T00:00:00+00:00'")
        await receiver.purge_expired()
        assert receiver.archive_bytes == 0
        return by_time

    run(_with(config, body))
    for path in config.storage.data_dir.rglob("*"):
        assert not path.is_file() or b"a secret of" not in path.read_bytes(), path


def test_a_note_on_an_upload_whose_folder_is_gone_is_kept_in_the_index(tmp_path):
    config = make_config(tmp_path)

    async def body(receiver):
        folder = _folder(config, await _send(receiver))
        folder.rename(tmp_path / "elsewhere")
        assert await receiver.annotate(1, **{**NOTHING, "note": "still here"})
        assert not folder.exists()

    run(_with(config, body))
    assert _in_index(config) == {"One": ("new", "still here", 0)}


@pytest.mark.parametrize("failing", ["replace", "fsync"])
def test_a_note_that_cannot_be_written_beside_the_upload_is_nowhere(tmp_path, monkeypatch, failing):
    config = make_config(tmp_path)

    async def body(receiver):
        folder = _folder(config, await _send(receiver))
        await receiver.annotate(1, **{**NOTHING, "note": "as it was"})
        size, before = receiver.archive_bytes, _on_disk(folder)
        for number, refusal in ((errno.EIO, StateError), (errno.ENOSPC, Unavailable)):

            def fails(*_args, number=number):
                raise OSError(number, os.strerror(number))

            with monkeypatch.context() as patch:
                patch.setattr(files_module.os, failing, fails)
                patch.setattr(room, "free_bytes", lambda _path: 0)
                with pytest.raises(refusal) as said:
                    await receiver.annotate(1, **{**NOTHING, "note": "another"})
            if refusal is Unavailable:
                assert said.value.refusal == NOT_ENOUGH_DISK_SPACE
            assert _on_disk(folder) == before
            assert receiver.archive_bytes == size == receiver._archive.size_bytes_sync()
            assert not list(folder.glob("*.tmp*")) and not list(folder.glob(".*"))

    run(_with(config, body))
    assert _in_index(config) == {"One": ("new", "as it was", 0)}


# -- a new index -----------------------------------------------------------------


@pytest.mark.parametrize("payload", [CSV, JSON], ids=["csv", "json"])
def test_an_index_that_is_made_from_the_archive_says_the_same(tmp_path, payload):
    config = make_config(tmp_path)

    async def write(receiver):
        await _send(receiver, payload)
        await receiver.annotate(2, note="n", review_status="reviewed", map_excluded=False)
        await receiver.annotate(3, note="", review_status="new", map_excluded=True)

    run(_with(config, write))
    said = _in_index(config)
    assert said == {"Two": ("reviewed", "n", 0), "Three": ("new", "", 1)}
    for _ in range(2):
        _forget_index(config)
        run(_with(config, _nothing))
        assert _in_index(config) == said


def _changed(config, folder: Path, change) -> None:
    """Put another file in the place of the one there, and no index."""
    path = folder / notes.FILE
    document = json.loads(path.read_text())
    path.write_text(json.dumps(change(document)))
    _forget_index(config)


def _moved(rows: int, lines: int):
    def change(document):
        for item in document["observations"]:
            item["row"] += rows
            item["line"] += lines
        return document

    return change


@pytest.mark.parametrize(
    ("rows", "lines", "is_found"),
    [
        (1, 0, True),  # The release that wrote it had one more observation before.
        (0, 1, False),
        (1, 1, False),
        (0, 0, True),
    ],
)
def test_an_observation_that_has_moved_is_found_and_never_another_device(
    tmp_path, caplog, rows, lines, is_found
):
    config = make_config(tmp_path)

    async def write(receiver):
        upload_id = await _send(receiver)
        await receiver.annotate(2, **{**NOTHING, "note": "about Two"})
        return _folder(config, upload_id)

    folder = run(_with(config, write))
    _changed(config, folder, _moved(rows, lines))

    async def look(receiver):
        # What fits nothing is kept in the file, whatever is written beside it.
        await receiver.annotate(1, **{**NOTHING, "note": "about One"})
        return [item["note"] for item in _on_disk(folder)]

    assert sorted(run(_with(config, look))) == ["about One", "about Two"]
    assert ("Two" in _in_index(config)) is is_found
    assert set(_in_index(config)) == {"One", "Two"} if is_found else {"One"}
    assert ("fit no observation: count=1" in caplog.text) is not is_found


def test_an_observation_is_the_one_of_this_line_with_this_address(tmp_path):
    database = WardriveDatabase(tmp_path / "wardrive.sqlite3")
    database.initialize_sync()
    with database._connect() as db:
        db.execute(
            "INSERT INTO uploads(upload_id,received_at,format,content_type,sha256,payload_bytes,"
            "archive_relative_path,indexed_at) VALUES('u','2026','csv','text/csv','0',1,'u','2026')"
        )
        for row, line, mac in ((1, 3, None), (2, 4, None), (3, 5, "02:00:00:00:00:01")):
            db.execute(
                "INSERT INTO observations(id,upload_id,source_row,mac,raw_json) "
                "VALUES(?,'u',?,?,?)",
                (row * 10, row, mac, json.dumps({"_source_row_number": line})),
            )
        finder = Finder(db, "u")
        assert finder.find(1, 3, None) == 10
        assert finder.find(3, 4, None) == 20
        assert finder.find(1, 9, None) is None
        assert finder.find(3, 9, "02:00:00:00:00:01") is None
        assert finder.find(1, 5, "02:00:00:00:00:01") == 30
        assert finder.find(3, 5, "02:00:00:00:00:02") is None
        assert finder.find(3, None, "02:00:00:00:00:01") is None
        # An earlier release may not have read the address that is in the line.
        assert finder.find(3, 5, None) == 30 == finder.find(1, 5, None)
        assert finder.find(3, None, None) is None
        assert Finder(db, "v").find(1, 3, None) is None


def test_a_leftover_that_somebody_wrote_on_is_set_aside_and_not_deleted(tmp_path):
    """The same file is sent again, and an entry which the index does not know has notes."""
    config = make_config(tmp_path)

    async def body(receiver):
        _, token = await receiver.add_source("Example node")

        async def send():
            return await receiver.accept(
                token=token,
                source=receiver.authenticate(token),
                payload=CSV,
                content_type="text/csv",
                idempotency_key="one",
            )

        upload_id = (await send()).upload_id
        await receiver.annotate(2, **{**NOTHING, "note": "worth keeping"})
        with receiver.database._connect() as db:
            db.execute("DELETE FROM uploads")
        assert (await send()).status == "accepted"
        assert not (_folder(config, upload_id) / notes.FILE).exists()
        [aside] = (config.storage.data_dir / "archive").glob(f"quarantine/*/entry/{notes.FILE}")
        assert "worth keeping" in aside.read_text()
        assert receiver.archive_bytes == receiver._archive.size_bytes_sync()

    run(_with(config, body))


# -- the two of them differ ------------------------------------------------------


def test_what_only_the_index_has_is_written_beside_the_uploads(tmp_path):
    """So does the first start of this release: there are no files yet."""
    config = make_config(tmp_path)

    async def write(receiver):
        upload_id = await _send(receiver)
        await receiver.annotate(2, **{**NOTHING, "note": "n"})
        return _folder(config, upload_id)

    folder = run(_with(config, write))
    expected = _on_disk(folder)
    (folder / notes.FILE).unlink()

    async def look(receiver):
        assert receiver.archive_bytes == receiver._archive.size_bytes_sync()
        return _on_disk(folder)

    assert run(_with(config, look)) == expected


def _list_wrongly(config, how) -> None:
    """The list of what is written on, made as ``how`` says, passed off as the right one."""
    name = "idx_obs_annotated"
    right = INDEXES[name]
    with closing(sqlite3.connect(_index(config))) as db:
        db.execute(f"DROP INDEX {name}")
        db.execute(f"CREATE INDEX {name} ON {how(right)}")
        db.execute("PRAGMA writable_schema=ON")
        made = f"CREATE INDEX {name} ON {right}"
        db.execute("UPDATE sqlite_master SET sql=? WHERE name=?", (made, name))
        db.commit()


def test_a_database_index_that_leaves_something_out_costs_no_note(tmp_path):
    """One wrong byte in it, and the list of what is written on has one less. The table does not."""
    config = make_config(tmp_path)

    async def write(receiver):
        folder = _folder(config, await _send(receiver))
        for number in (1, 2, 3):
            await receiver.annotate(number, **{**NOTHING, "note": f"{number}"})
        return folder

    folder = run(_with(config, write))
    _list_wrongly(config, lambda on: f"{on} AND id<>2")

    async def body(receiver):
        with receiver.database._read() as db:
            assert len(notes.of_upload(db, folder.name)) == 2
        assert _said(folder) == {1: "1", 2: "2", 3: "3"}
        await receiver.annotate(3, **{**NOTHING, "note": "third"})
        assert _said(folder) == {1: "1", 2: "2", 3: "third"}
        await receiver.annotate(1, **NOTHING)
        assert _said(folder) == {2: "2", 3: "third"}

    run(_with(config, body))


def test_what_is_written_just_now_is_filed_whatever_the_database_index_says(tmp_path, monkeypatch):
    config = make_config(tmp_path)

    async def body(receiver):
        folder = _folder(config, await _send(receiver))
        monkeypatch.setattr(notes, "of_upload", lambda _db, _upload_id: [])
        await receiver.annotate(2, **{**NOTHING, "note": "written"})
        assert _said(folder) == {2: "written"}

    run(_with(config, body))


def test_a_note_never_gets_into_the_file_of_another_upload(tmp_path):
    """Also where the database index says that it is of that one: the other may be deleted."""
    config = make_config(tmp_path)

    async def write(receiver):
        folder = _folder(config, await _send(receiver))
        await _send(receiver, key="another", payload=CSV + b"\n02:00:00:00:00:09,Nine,WIFI,,")
        await receiver.annotate(2, **{**NOTHING, "note": "of the first"})
        await receiver.annotate(5, **{**NOTHING, "note": "of the other"})
        return folder

    folder = run(_with(config, write))
    with closing(sqlite3.connect(_index(config))) as db:
        [(of_five,)] = db.execute("SELECT upload_id FROM observations WHERE id=5")
    assert of_five != folder.name
    _list_wrongly(
        config,
        lambda on: on.replace(
            "(upload_id)", f"(CASE id WHEN 5 THEN '{folder.name}' ELSE upload_id END)"
        ),
    )

    async def look(receiver):
        with receiver.database._read() as db:
            listed = "SELECT id FROM observations INDEXED BY idx_obs_annotated WHERE upload_id=?"
            query = f"{listed} AND {notes.ANNOTATED_SQL}"
            assert {row[0] for row in db.execute(query, (folder.name,))} == {2, 5}
        await receiver.annotate(1, **{**NOTHING, "note": "of the first too"})

    run(_with(config, look))
    assert _said(folder) == {1: "of the first too", 2: "of the first"}


def test_a_note_that_was_cut_off_between_the_file_and_the_index_is_in_both(tmp_path, monkeypatch):
    config = make_config(tmp_path)

    async def write(receiver):
        upload_id = await _send(receiver)
        await receiver.annotate(1, **{**NOTHING, "note": "to be taken back"})
        await receiver.annotate(3, **{**NOTHING, "note": "stays"})
        return _folder(config, upload_id)

    folder = run(_with(config, write))
    finished = [item for item in _on_disk(folder) if item["row"] == 3]
    finished.append({**finished[0], "row": 2, "line": 3, "mac": "02:00:00:00:00:02", "note": "new"})
    (folder / notes.FILE).write_text(json.dumps({"version": 1, "observations": finished}))
    (folder / f".{notes.FILE}.tmp-0a1b2c3d").write_text("half of")

    async def look(receiver):
        assert not list(folder.glob(".*"))
        assert receiver.archive_bytes == receiver._archive.size_bytes_sync()
        log = receiver.database.audit_log_sync()["items"]
        return [row["details"] for row in log if row["action"] == "annotations_put_back"]

    said = run(_with(config, look))
    in_index = _in_index(config)
    assert in_index["Two"] == ("new", "new", 0) and in_index["Three"] == ("new", "stays", 0)
    # What only the index has is written into the file, not taken back: an answered change
    # is never undone, and nobody can tell the two cases apart.
    assert in_index["One"] == ("new", "to be taken back", 0)
    assert {item["note"] for item in _on_disk(folder)} == {"new", "stays", "to be taken back"}
    assert said == [{"observations": 1}]
    # And that is all of it.
    assert run(_with(config, look)) == said


@pytest.mark.parametrize(
    "harm",
    [
        pytest.param(lambda path: path.write_text("{"), id="half"),
        pytest.param(lambda path: path.write_bytes(b"\xff\x00"), id="no text"),
        pytest.param(lambda path: path.write_text("[" * 100_000), id="deep"),
        pytest.param(lambda path: path.write_text("[]"), id="no object"),
        pytest.param(lambda path: path.write_text('{"version":2,"observations":[]}'), id="newer"),
        pytest.param(
            lambda path: path.write_text('{"version":1,"observations":[{"row":1}]}'), id="fields"
        ),
        pytest.param(
            lambda path: path.write_text(path.read_text().replace('"new"', '"unheard of"')),
            id="state",
        ),
        pytest.param(
            lambda path: path.write_text(path.read_text().replace("in the", "\\ud83d")),
            id="half a letter",
        ),
        pytest.param(
            lambda path: path.write_text(path.read_text().replace('"02:', '"\\udc00')),
            id="half a letter in the address",
        ),
        pytest.param(
            lambda path: path.write_text(path.read_text().replace('"row":2', '"row":1' + "0" * 25)),
            id="row too high",
        ),
        pytest.param(
            lambda path: path.write_text(path.read_text().replace('"row":2', '"row":0')),
            id="no row",
        ),
        pytest.param(lambda path: (path.unlink(), path.mkdir()), id="folder"),
        pytest.param(lambda path: (path.unlink(), os.mkfifo(path)), id="pipe"),
        pytest.param(
            # To a file that could be read.
            lambda path: path.symlink_to(shutil.move(path, path.parents[4] / f"away{len(NAMES)}")),
            id="link",
        ),
    ],
)
def test_a_file_that_cannot_be_read_is_set_aside_and_costs_nothing_else(tmp_path, caplog, harm):
    config = make_config(tmp_path)

    async def write(receiver):
        upload_id = await _send(receiver)
        await receiver.annotate(2, **{**NOTHING, "note": "in the index too"})
        return _folder(config, upload_id)

    folder = run(_with(config, write))
    harm(folder / notes.FILE)

    async def look(receiver):
        assert receiver.refusal is None
        assert receiver.database.upload_ids_sync() == {folder.name}

    run(_with(config, look))
    assert os.path.lexists(folder / notes.UNREADABLE)
    assert "cannot be read from its file, which is moved aside" in caplog.text
    assert "in the index too" not in caplog.text
    # The index had it all, so there is a new file.
    assert [item["note"] for item in _on_disk(folder)] == ["in the index too"]

    # Without the index what is in the file is lost for now, and the upload is not. Nor is
    # the first one that was set aside.
    harm(folder / notes.FILE)
    first = (folder / notes.UNREADABLE).lstat()
    _forget_index(config)
    run(_with(config, look))
    assert (folder / notes.UNREADABLE).lstat() == first
    assert len(list(folder.glob("annotations.unreadable-????????.json"))) == 1
    assert not os.path.lexists(folder / notes.FILE)


@pytest.mark.parametrize(
    "as_it_was", ["' ' || mac || char(9)", "replace(mac,':','-')", "replace(mac,':','')"]
)
def test_an_address_that_an_earlier_release_stored_as_the_file_had_it(tmp_path, as_it_was):
    """The same device has another address in a new index, and what was written on it stays."""
    config = make_config(tmp_path)

    async def write(receiver):
        folder = _folder(config, await _send(receiver))
        for number, note in ((1, "one"), (2, "two")):
            await receiver.annotate(number, **{**NOTHING, "note": note})
        return folder

    folder = run(_with(config, write))
    said = _in_index(config)
    earlier = f"UPDATE observations SET mac={as_it_was}"  # nosec B608 - constants above
    (folder / notes.FILE).unlink()
    _write_in_index(config, earlier)
    run(_with(config, _nothing))
    assert [item["mac"][-2:] for item in _on_disk(folder)] == ["01", "02"]
    _forget_index(config)
    run(_with(config, _nothing))
    assert _in_index(config) == said

    # And where the index is made anew before there was a file.
    (folder / notes.FILE).unlink()
    _write_in_index(config, earlier, "UPDATE meta SET value='7' WHERE key='schema_version'")
    about = run(_with(config, _anew))
    assert (about["annotations"], about["not_taken_over"]) == (2, 0)
    assert _in_index(config) == said


@pytest.mark.parametrize("is_made_anew", [False, True])
def test_what_an_earlier_release_wrote_into_the_index_alone_counts(tmp_path, is_made_anew):
    """It was put in the place of this one for a while, and does not know the files."""
    config = make_config(tmp_path)

    async def write(receiver):
        folder = _folder(config, await _send(receiver))
        for number, note in ((1, "first"), (2, "to be deleted"), (3, "stays")):
            await receiver.annotate(number, **{**NOTHING, "note": note})
        other = _folder(config, await _send(receiver, JSON, "two"))
        await receiver.annotate(5, **{**NOTHING, "note": "of the other"})
        return folder, other

    folder, other = run(_with(config, write))
    assert _filed(config) == "1"
    trail = (
        "INSERT INTO audit_log(created_at,action,target_type,target_id) "
        "VALUES('2026-12-27T00:00:00+00:00','update_observation','observation','{}')"
    )
    _write_in_index(
        config,
        f"UPDATE meta SET value='{7 if is_made_anew else 9}' WHERE key='schema_version'",
        "CREATE TABLE migration_state(name TEXT)",
        "UPDATE observations SET note='second' WHERE id=1",
        "UPDATE observations SET note='' WHERE id=2",
        "UPDATE observations SET review_status='ignored' WHERE id=4",
        *(trail.format(number) for number in (1, 2, 4)),
        # It indexed the other one anew, and nobody has written on it there.
        "UPDATE observations SET note='' WHERE id=5",
        "UPDATE audit_log SET target_id='99' WHERE target_id='5'",
    )
    if is_made_anew:
        about = run(_with(config, _anew))
        assert (about["annotations"], about["not_taken_over"]) == (4, 0)
    else:
        run(_with(config, _nothing))
    with closing(sqlite3.connect(_index(config))) as db:
        in_index = db.execute(
            f"SELECT upload_id,source_row,note FROM observations WHERE {ANNOTATED_SQL}"
        ).fetchall()
    assert {*in_index} == {
        (folder.name, 1, "second"),
        (folder.name, 3, "stays"),
        (folder.name, 4, ""),
        (other.name, 1, "of the other"),
    }
    assert _said(folder) == {1: "second", 3: "stays", 4: ""}
    assert _said(other) == {1: "of the other"}
    assert _filed(config) == "1"
    # From now on the file counts again.
    said = json.loads((folder / notes.FILE).read_text())
    said["observations"][0]["note"] = "third"
    (folder / notes.FILE).write_text(json.dumps(said))
    run(_with(config, _nothing))
    assert _said(folder)[1] == "third"


@pytest.mark.parametrize("is_made_anew", [False, True])
def test_a_note_that_was_changed_while_the_folder_was_away_counts(tmp_path, is_made_anew):
    config = make_config(tmp_path)
    away = tmp_path / "away"

    async def write(receiver):
        folder = _folder(config, await _send(receiver))
        for number in (1, 2, 3):
            await receiver.annotate(number, **{**NOTHING, "note": "first"})
        folder.rename(away)
        await receiver.annotate(1, **{**NOTHING, "note": "second"})
        await receiver.annotate(2, **NOTHING)
        return folder

    folder = run(_with(config, write))
    assert _filed(config) == "0"
    run(_with(config, _nothing))
    assert _filed(config) == "0"  # It is still away.
    if is_made_anew:
        # The old file goes into the new index, and then what the old one says.
        away.rename(folder)
        _write_in_index(config, "UPDATE meta SET value='7' WHERE key='schema_version'")
        about = run(_with(config, _anew))
        assert (about["annotations"], about["not_taken_over"]) == (2, 0)
        assert _in_index(config)["One"] == ("new", "second", 0)
        assert _said(folder) == {1: "second", 3: "first"}
        return

    async def back(receiver):
        away.rename(folder)
        # Before anything was compared, somebody writes on another one of them.
        await receiver.annotate(4, **{**NOTHING, "note": "new"})
        return _said(folder)

    expected = {1: "second", 3: "first", 4: "new"}
    assert run(_with(config, back)) == expected
    run(_with(config, _nothing))
    assert _said(folder) == expected and _filed(config) == "1"
    assert _in_index(config)["One"] == ("new", "second", 0)


@pytest.mark.parametrize("failing", [False, True])
def test_what_only_the_file_has_is_not_lost_with_the_next_note(tmp_path, monkeypatch, failing):
    """Somebody has repaired it by hand while the receiver runs."""
    config = make_config(tmp_path)

    def fails(*_args):
        raise OSError(errno.EIO, "Input/output error")

    async def body(receiver):
        folder = _folder(config, await _send(receiver))
        await receiver.annotate(3, **{**NOTHING, "note": "by hand"})
        repaired = (folder / notes.FILE).read_bytes()
        await receiver.annotate(3, **NOTHING)
        await receiver.annotate(1, **{**NOTHING, "note": "first"})
        first = json.loads((folder / notes.FILE).read_text())
        first["observations"] += json.loads(repaired)["observations"]
        (folder / notes.FILE).write_text(json.dumps(first))
        if failing:
            with monkeypatch.context() as patch:
                patch.setattr(files_module, "fsync_directory", fails)
                with pytest.raises(StateError):
                    await receiver.annotate(2, **{**NOTHING, "note": "refused"})
            assert _said(folder) == {1: "first", 3: "by hand"}
        else:
            await receiver.annotate(2, **{**NOTHING, "note": "second"})
            assert _said(folder) == {1: "first", 2: "second", 3: "by hand"}

    run(_with(config, body))
    assert ("Three" in _in_index(config)) is not failing


@pytest.mark.parametrize("is_made_anew", [False, True])
def test_of_two_entries_of_one_upload_the_one_with_the_notes_is_taken(tmp_path, is_made_anew):
    config = make_config(tmp_path)

    async def body(receiver):
        folder = _folder(config, await _send(receiver))
        await receiver.annotate(2, **{**NOTHING, "note": "worth keeping"})
        copy = folder.parents[1] / "2020-01-01" / folder.name
        shutil.copytree(folder, copy)
        (copy / notes.FILE).unlink()
        if is_made_anew:
            assert (await _anew(receiver))["annotations"] == 1
        return folder

    folder = run(_with(config, body))
    if not is_made_anew:
        _forget_index(config)
        run(_with(config, _nothing))
    assert _folder(config, folder.name) == folder
    assert _in_index(config) == {"Two": ("new", "worth keeping", 0)}


def test_nobody_tidies_up_beside_somebody_who_is_writing(tmp_path, monkeypatch):
    """A re-index deletes what a crash left of a file, and that looks the same."""
    config = make_config(tmp_path)

    async def body(receiver):
        folder = _folder(config, await _send(receiver))
        replace, tidying = os.replace, []

        def slowly(source, target):
            if Path(target).name == notes.FILE:
                keep, folder_of = receiver.database.keep_annotations_sync, receiver._archive
                tidying.append(threading.Thread(target=keep, args=(folder_of.folder_sync,)))
                tidying[0].start()
                tidying[0].join(0.3)
            replace(source, target)

        monkeypatch.setattr(files_module.os, "replace", slowly)
        assert await receiver.annotate(1, **{**NOTHING, "note": "written"})
        tidying[0].join()
        assert _said(folder) == {1: "written"}

    run(_with(config, body))


def test_what_is_written_while_the_archive_is_measured_is_counted_once(tmp_path, monkeypatch):
    config = make_config(tmp_path)

    async def body(receiver):
        await _send(receiver)
        measure, writing = receiver._archive.size_bytes_sync, []

        def write() -> None:
            receiver._annotate_sync(
                1,
                **{**NOTHING, "note": "written"},
                folder_of=receiver._archive.folder_sync,
            )

        def slowly() -> int:
            size = measure()
            writing.append(threading.Thread(target=write))
            writing[0].start()
            writing[0].join(0.3)
            return size

        with monkeypatch.context() as patch:
            patch.setattr(receiver._archive, "size_bytes_sync", slowly)
            receiver._measure_sync()
        writing[0].join()
        assert receiver.archive_bytes == measure()

    run(_with(config, body))


def test_a_number_that_is_another_observation_now_is_not_written_on(tmp_path):
    """An index that was made anew has other numbers, and a page can still be open."""
    config = make_config(tmp_path)

    async def body(receiver):
        first, second = await _send(receiver), await _send(receiver, JSON, "two")
        note = {**NOTHING, "note": "of the second"}
        assert await receiver.annotate(6, **note, place=(second, 2))
        for place in ((first, 2), (second, 3), (second, None)):
            with pytest.raises(AdminError) as refused:
                await receiver.annotate(6, **{**NOTHING, "note": "another"}, place=place)
            assert (refused.value.status, refused.value.code) == (409, "observation_changed")
        assert _said(_folder(config, second)) == {2: "of the second"}
        assert not (_folder(config, first) / notes.FILE).exists()

    run(_with(config, body))


def test_a_disk_that_does_not_take_the_files_does_not_stop_the_start(tmp_path, monkeypatch, caplog):
    config = make_config(tmp_path)

    async def write(receiver):
        upload_id = await _send(receiver)
        await receiver.annotate(2, **{**NOTHING, "note": "n"})
        return _folder(config, upload_id)

    folder = run(_with(config, write))
    (folder / notes.FILE).unlink()

    def fails(*_args):
        raise OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(files_module, "fsync_directory", fails)
        run(_with(config, _nothing))
    assert "tried again at the next start: uploads=1" in caplog.text
    assert _filed(config) == "0"
    run(_with(config, _nothing))
    assert len(_on_disk(folder)) == 1
    assert _filed(config) == "1"


def _filed(config) -> str:
    with closing(sqlite3.connect(_index(config))) as db:
        return db.execute("SELECT value FROM meta WHERE key='annotations_filed'").fetchone()[0]


# -- the audit trail ---------------------------------------------------------------


def test_the_audit_trail_ends_after_twelve_months(tmp_path):
    config = make_config(tmp_path)

    async def body(receiver):
        await _send(receiver)
        for number in (1, 2, 3):
            await receiver.annotate(number, **{**NOTHING, "note": "n"})
        with receiver.database._connect() as db:
            now = db.execute("SELECT MAX(created_at) FROM audit_log").fetchone()[0]
            for number, days in ((2, 366), (4, 364)):
                at = (datetime.fromisoformat(now) - timedelta(days=days)).isoformat()
                db.execute("UPDATE audit_log SET created_at=? WHERE id=?", (at, number))
            # By a clock that was wrong, and damaged. They go with the one after them.
            for number, at in ((1, "2099-01-01T00:00:00+00:00"), (3, "\ufffd026-01-01")):
                db.execute("UPDATE audit_log SET created_at=? WHERE id=?", (at, number))
        await receiver.purge_expired()
        kept = [row["id"] for row in receiver.database.audit_log_sync()["items"]]
        assert {3, 4} <= {*kept} and not {1, 2} & {*kept}
        with receiver.database._connect() as db:
            db.execute("UPDATE audit_log SET created_at='2020' WHERE id=4")
        await receiver.purge_expired()
        kept = [row["id"] for row in receiver.database.audit_log_sync()["items"]]
        assert not {3, 4} & {*kept}
        return kept

    kept = run(_with(config, body))

    async def anew(receiver):
        # Nothing is said to be missing of what was deleted because its time was up.
        with closing(sqlite3.connect(_index(config))) as db:
            db.execute("UPDATE meta SET value='7' WHERE key='schema_version'")
            db.commit()
        await receiver.rebuild()
        await receiver._rebuilding
        about = await receiver.about_rebuild()
        assert (about["state"], about["not_taken_over"]) == ("done", 0)
        assert about["audit_rows"] == len(kept)

    run(_with(config, anew))


def test_what_was_searched_for_is_named_as_the_documents_say(tmp_path):
    """And by nothing at all if the key cannot be read, not by the text."""
    config = make_config(tmp_path)
    key = config.storage.data_dir / "audit_key.json"
    key.parent.mkdir(mode=0o700)

    async def body(receiver):
        await _send(receiver)
        searched = {"query": " Example & Sons "}
        await receiver.export(
            fmt="csv", profile="evidence", precision=2, filters=searched, described=searched
        )
        [said] = [
            row["details"]["filters"]
            for row in receiver.database.audit_log_sync()["items"]
            if row["action"] == "evidence_exported"
        ]
        return said

    # printf 'wardrive-audit-search-v1\\0example & sons' |
    #     openssl dgst -sha256 -mac HMAC -macopt hexkey:000102...1f
    key.write_text(json.dumps({"key": bytes(range(32)).hex()}))
    assert run(_with(config, body)) == "query_hmac=8e201fd1912e3f1f3d1f98edda0e5f23"
    _forget_index(config)
    shutil.rmtree(config.storage.data_dir / "archive")
    key.write_text("{}")
    assert run(_with(config, body)) == "query_hmac=unknown"


def test_an_audit_trail_that_cannot_be_tidied_leaves_the_run_unfinished(tmp_path, monkeypatch):
    def fails(_cutoff):
        raise sqlite3.OperationalError("disk I/O error")

    async def body(receiver):
        monkeypatch.setattr(receiver.database, "forget_audit_sync", fails)
        assert (await receiver.purge_expired())["complete"] is False

    run(_with(make_config(tmp_path), body))


def test_an_earlier_search_is_named_by_the_key_once_there_is_room_for_one(tmp_path, monkeypatch):
    config = make_config(tmp_path)

    async def write(receiver):
        for action, details in (
            ("data_exported", {"filters": "query=Example&radio_type=WIFI"}),
            ("lookup_list_added", {"url": "https://raw.githubusercontent.com/a/b/c?query=d"}),
        ):
            await receiver._audit(action, "service", "x", details)

    run(_with(config, write))
    (config.storage.data_dir / "audit_key.json").unlink()
    make, calls = receiver_module.load_or_create_key, []

    def full_at_first(path):
        calls.append(path)
        if len(calls) == 1:
            raise StateError("cannot write audit_key.json: No space left on device")
        return make(path)

    monkeypatch.setattr(receiver_module, "load_or_create_key", full_at_first)

    async def look(receiver):
        return {r["action"]: r["details"] for r in receiver.database.audit_log_sync()["items"]}

    said = run(_with(config, look))
    assert "query_hmac=" in said["data_exported"]["filters"]
    assert "unknown" not in said["data_exported"]["filters"]
    # And what is no search is left alone.
    assert said["lookup_list_added"]["url"].endswith("?query=d")


def test_whoever_reads_the_trail_does_not_learn_what_was_searched_for(tmp_path):
    config = make_config(tmp_path)
    searched = ["02:00:00:00:00:01", " 02:00:00:00:00:01", "Example & Sons=x"]

    async def body(receiver):
        await _send(receiver)
        for text in searched:
            await receiver.export(
                fmt="csv",
                profile="evidence",
                precision=2,
                filters={"query": text, "radio_type": "WIFI"},
                described={"query": text, "radio_type": "WIFI"},
            )
        log = receiver.database.audit_log_sync()["items"]
        return [row["details"]["filters"] for row in log if row["action"] == "evidence_exported"]

    other, same, first = run(_with(config, body))
    assert first == same != other  # The same question can be told from another one.
    assert all("radio_type=WIFI" in said and "query_hmac=" in said for said in (first, other))
    stored = _index(config).read_bytes()
    assert b"filters" in stored and b"Example &" not in stored and b"Example+%26" not in stored
    # On another install the same question has another name.
    elsewhere = make_config(tmp_path / "elsewhere")
    assert first not in run(_with(elsewhere, body))
