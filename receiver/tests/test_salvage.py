"""What people did is taken over from an index that is damaged, and what is lost is counted."""

from __future__ import annotations

import hashlib
import json
import random
import shutil
import sqlite3
import time
from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from wardrive_receiver import salvage
from wardrive_receiver.database import WardriveDatabase

PAGE = 4096
UPLOADS, ROWS = 4, 300
OF_ALL = UPLOADS * ROWS
CUTOFF = datetime(2026, 10, 1, tzinfo=UTC)
LONG_AGO = "2026-01-01T00:00:00+00:00"
NOTHING_IS_LOST = {
    "not_taken_over": 0,
    "observations_unread": 0,
    "parts_unread": 0,
    "uploads_lost": 0,
}


def _id(number: int) -> str:
    return f"{number:032x}"


def _drive(names: Iterable[int]) -> bytes:
    rows = [f"02:00:00:00:{n >> 8:02x}:{n & 255:02x},Example {n},WIFI" for n in names]
    return "\n".join(["MAC,SSID,Type", *rows]).encode()


def _add(database: WardriveDatabase, number: int, payload: bytes, **about: object) -> None:
    metadata = {
        "submission_id": _id(number),
        "format": "csv",
        "received_at": "2026-10-12T01:00:00+00:00",
        **about,
    }
    database.ingest_upload_sync(payload, metadata, f"incoming/2026-10-12/{_id(number)}")


def _index(path: Path, uploads: Iterable[int] = range(1, 1 + UPLOADS)) -> WardriveDatabase:
    database = WardriveDatabase(path)
    database.initialize_sync()
    for number in uploads:
        _add(database, number, _drive(range(number, number + ROWS)))
    return database


def _change(path: Path, *statements: tuple[str, tuple[object, ...]] | str) -> None:
    with closing(sqlite3.connect(path)) as db:
        for statement in statements:
            db.execute(*((statement,) if isinstance(statement, str) else statement))
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def _entry(target: int | str, action: str = "update_observation", kind: str = "observation"):
    return (
        "INSERT INTO audit_log(created_at,action,target_type,target_id,details_json) "
        "VALUES('2026-10-12T02:00:00+00:00',?,?,?,'{\"note\":true}')",
        (action, kind, str(target)),
    )


def _forget(path: Path, *uploads: int) -> None:
    """The archive does not have these uploads any more, so the new index has not either."""
    for number in uploads:
        for table in ("observations", "uploads"):
            _change(path, f"DELETE FROM {table} WHERE upload_id='{_id(number)}'")


@pytest.fixture(scope="module")
def made(tmp_path_factory) -> Path:
    """An index with a note on every observation, and one with nothing but the uploads."""
    directory = tmp_path_factory.mktemp("made")
    _index(directory / "old")
    _change(
        directory / "old",
        "UPDATE observations SET note='note '||upload_id||' '||source_row",
        *(_entry(n) for n in range(1, OF_ALL, 6)),
    )
    # The uploads come in another order, so every number is another one.
    _index(directory / "new", range(UPLOADS, 0, -1))
    _change(directory / "new")
    return directory


@pytest.fixture
def old(made, tmp_path) -> Path:
    for name in ("old", "new"):
        shutil.copy(made / name, tmp_path / name)
    return tmp_path / "old"


def _take_over(old: Path) -> tuple[dict[str, int], dict[tuple[str, int], str]]:
    """What is said of it, and the notes that are in the new index."""
    new = old.with_name("new")
    said = WardriveDatabase(new).take_over_sync(old, CUTOFF)
    with closing(sqlite3.connect(new)) as db:
        rows = db.execute("SELECT upload_id,source_row,note FROM observations WHERE note<>''")
        return said, {(upload_id, row): note for upload_id, row, note in rows}


def _expected() -> dict[tuple[str, int], str]:
    return {
        (_id(upload), row): f"note {_id(upload)} {row}"
        for upload in range(1, 1 + UPLOADS)
        for row in range(1, 1 + ROWS)
    }


# -- pages that are changed by hand -------------------------------------------------------


def _pages(path: Path, table: str) -> list[int]:
    """Where each page begins that holds rows of a table."""
    with closing(sqlite3.connect(path)) as db:
        (root,) = db.execute("SELECT rootpage FROM sqlite_master WHERE name=?", (table,)).fetchone()
    data = path.read_bytes()

    def leaves(page: int) -> list[int]:
        start = (page - 1) * PAGE
        if data[start] != 5:
            return [start]
        cells = int.from_bytes(data[start + 3 : start + 5], "big")
        children = [
            int.from_bytes(data[start + 8 : start + 12], "big"),  # the last one
            *(
                int.from_bytes(data[cell : cell + 4], "big")
                for cell in (
                    start + int.from_bytes(data[at : at + 2], "big")
                    for at in range(start + 12, start + 12 + 2 * cells, 2)
                )
            ),
        ]
        return [leaf for child in (*children[1:], children[0]) for leaf in leaves(child)]

    return leaves(root)


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = 0
    for size in range(1, 10):
        byte = data[at + size - 1]
        value = value << 7 | byte & 0x7F
        if byte < 0x80:
            return value, size
    raise AssertionError("not met here")


def _numbers(path: Path, table: str) -> list[dict[int, int]]:
    """For each page the numbers of its rows, and where each of them stands in the file."""
    data, pages = path.read_bytes(), []
    for start in _pages(path, table):
        cells = int.from_bytes(data[start + 3 : start + 5], "big")
        page = {}
        for at in range(start + 8, start + 8 + 2 * cells, 2):
            cell = start + int.from_bytes(data[at : at + 2], "big")
            cell += _varint(data, cell)[1]
            page[_varint(data, cell)[0]] = cell
        pages.append(page)
    return pages


def _where(path: Path, table: str, number: int) -> int:
    return next(page[number] for page in _numbers(path, table) if number in page)


def _write(path: Path, at: int, what: bytes) -> None:
    with path.open("r+b") as handle:
        handle.seek(at)
        handle.write(what)


def _renumber(path: Path, table: str, number: int, to: int) -> None:
    """Change the number of a row where it stands in the file, and nothing else."""
    assert number >= 128, "it takes one byte only"
    _write(path, _where(path, table, number), bytes((0x80 | to >> 7, to & 0x7F)))


def _wreck(path: Path, table: str, *pages: int) -> int:
    """Overwrite pages that hold rows of a table. Return how many rows were in them."""
    data, rows = path.read_bytes(), 0
    for start in [_pages(path, table)[page] for page in pages]:
        rows += int.from_bytes(data[start + 3 : start + 5], "big")
        _write(path, start, b"\xa5" * PAGE)
    return rows


@pytest.mark.parametrize(
    ("number", "to"),
    [(700, 700 ^ 8), (700, 9000), (OF_ALL, 200), (1 + ROWS, 128)],
    ids=["one bit", "too high", "the last one", "the first of an upload"],
)
def test_a_row_is_known_by_what_it_says_and_not_by_its_number(old, number, to):
    _renumber(old, "observations", number, to)
    said, notes = _take_over(old)
    assert notes == _expected()
    assert said == {"annotations": OF_ALL, "audit_rows": OF_ALL // 6, **NOTHING_IS_LOST}


@pytest.mark.parametrize(
    ("number", "to"),
    [(150, 9000), (150, 128), (OF_ALL, 140)],
    ids=["too high", "too low", "the last one"],
)
def test_a_wrong_number_does_not_lead_past_the_rows_behind_an_unreadable_place(old, number, to):
    _renumber(old, "observations", number, to)
    lost = _wreck(old, "observations", 20, 22, 30)
    said, notes = _take_over(old)
    assert said["observations_unread"] == lost and len(notes) == OF_ALL - lost


@pytest.mark.parametrize("table", ["observations", "audit_log"])
def test_a_row_that_is_met_twice_is_taken_over_once(old, table):
    """SQLite looks for a number in the middle of a page first. This one sends it back there."""
    page = next(list(page) for page in _numbers(old, table) if min(page) >= 128)
    _renumber(old, table, page[(len(page) - 1) // 2], 9000)
    _write(old, _where(old, table, page[-3]) + 2, b"\x7f")
    said, notes = _take_over(old)
    lost = said["observations_unread" if table == "observations" else "not_taken_over"]
    assert 1 <= lost <= 4  # Its neighbours cannot be looked for by their numbers.
    assert (len(notes), said["annotations"]) == (OF_ALL - lost * (table == "observations"),) * 2
    assert said["audit_rows"] == OF_ALL // 6 - lost * (table == "audit_log")


def test_the_rows_before_the_last_page_are_there_when_that_cannot_be_read(old):
    lost = _wreck(old, "observations", 5, -1)
    said, notes = _take_over(old)
    assert said["observations_unread"] == lost and len(notes) == OF_ALL - lost


def test_a_row_that_cannot_be_read_behind_many_numbers_that_are_not_in_use(old):
    """As after the deletion of a large upload. Each of these numbers is no place of its own."""
    _change(
        old,
        "UPDATE observations SET id=id+500000 WHERE id>600",
        "UPDATE sqlite_sequence SET seq=seq+500000 WHERE name='observations'",
    )
    # The first of what is in a row is the length of the list that says what is in it.
    _write(old, _where(old, "observations", 500_601) + 3, b"\x7f")
    said, notes = _take_over(old)
    assert said["observations_unread"] == 1 and len(notes) == OF_ALL - 1


def test_a_row_with_a_wrong_number_that_cannot_be_read_either(old):
    """It is the last one of its page, so its number is what SQLite finds there."""
    number = max(_numbers(old, "observations")[20])
    _renumber(old, "observations", number, 9000)
    _write(old, _where(old, "observations", 9000) + 2, b"\x7f")
    said, notes = _take_over(old)
    assert said["observations_unread"] == 1 and len(notes) == OF_ALL - 1


def test_a_number_beyond_belief_takes_neither_the_time_nor_the_memory(old):
    _change(old, f"UPDATE observations SET id={2**61} WHERE id={OF_ALL}")
    _wreck(old, "observations", 3, 5, 7)
    began = time.monotonic()
    said, notes = _take_over(old)
    assert time.monotonic() - began < 10
    assert 0 < said["observations_unread"] < OF_ALL / 4
    assert len(notes) == said["annotations"] == OF_ALL - said["observations_unread"]
    assert notes.items() <= _expected().items()


@pytest.mark.parametrize("table", ["observations", "audit_log"])
def test_rows_that_go_missing_without_an_error_are_counted(old, table):
    """A page that says that it holds fewer rows than it does. SQLite believes it."""
    data = bytearray(old.read_bytes())
    start = _pages(old, table)[2]
    cells = int.from_bytes(data[start + 3 : start + 5], "big")
    data[start + 3 : start + 5] = (2).to_bytes(2, "big")
    old.write_bytes(data)
    said, notes = _take_over(old)
    lost = cells - 2
    assert lost > 0
    if table == "observations":
        expected = {"annotations": OF_ALL - lost, "audit_rows": OF_ALL // 6}
        assert said == {**expected, **NOTHING_IS_LOST, "observations_unread": lost}
    else:
        expected = {"annotations": OF_ALL, "audit_rows": OF_ALL // 6 - lost}
        assert said == {**expected, **NOTHING_IS_LOST, "not_taken_over": lost}
    assert len(notes) == said["annotations"]


@pytest.mark.parametrize("seed", range(60))
def test_whatever_is_damaged_nothing_is_lost_in_silence(old, seed):
    """A sector of a page is overwritten, or a byte of it. It may hit anything."""
    chance = random.Random(seed)
    data = bytearray(old.read_bytes())
    start = chance.choice(_pages(old, chance.choice(["observations", "observations", "audit_log"])))
    size = chance.choice([512, 512, 16, 1])
    start += chance.randrange(PAGE // size) * size
    data[start : start + size] = chance.choice([bytes(size), chance.randbytes(size)])
    old.write_bytes(data)
    said, notes = _take_over(old)
    counted = said["not_taken_over"] + said["observations_unread"]
    lost = OF_ALL - len(notes)
    assert lost <= counted
    # And none is on an observation that another one was written on. A letter may have changed.
    of_others = {note: which for which, note in _expected().items()}
    assert all(of_others.get(note, which) == which for which, note in notes.items())


def test_after_too_many_unreadable_places_the_rest_is_counted(old, monkeypatch):
    monkeypatch.setattr(salvage, "MAX_GAPS", 1)
    _wreck(old, "observations", 4, 6, 8)
    said, notes = _take_over(old)
    assert 0 < len(notes) == said["annotations"] == OF_ALL - said["observations_unread"]
    assert len(notes) < OF_ALL / 4


def test_an_index_that_does_not_know_its_uploads_any_more(old):
    """Nobody can say how many observations it had, so all that are not there count."""
    _wreck(old, "uploads", 0)
    _change(old, "DELETE FROM observations WHERE source_row=7")
    said, notes = _take_over(old)
    assert said["parts_unread"] == 1 and said["observations_unread"] == UPLOADS
    assert len(notes) == said["annotations"] == OF_ALL - UPLOADS


# -- which observation it is -----------------------------------------------------------------


def _stream(lines: Iterable[str]) -> bytes:
    return "\n".join(lines).encode()


def test_a_note_goes_to_the_same_line_of_the_file(tmp_path):
    """An earlier release made an observation of a line that is left out now."""
    here = [f"{ADDRESS},Example {n},WIFI" for n in range(5)]
    payload = _stream(["MAC,SSID,Type", *here])
    old = _index(tmp_path / "old", [])
    new = _index(tmp_path / "new", [])
    for database in (old, new):
        _add(database, 1, payload)
    # So the first line had a row before, and each has the place of the next one now.
    _change(
        tmp_path / "old",
        "UPDATE observations SET note=ssid, source_row=source_row+10",
        "UPDATE observations SET source_row=source_row-9",
        f"INSERT INTO observations(upload_id,source_row,mac,raw_json,note) "
        f"VALUES('{_id(1)}',1,'{ADDRESS}','{{\"_source_row_number\":99}}','left out')",
        "UPDATE uploads SET record_count=6",
        _entry(1),
        _entry(5),
    )
    said, _ = _take_over(tmp_path / "old")
    expected = {"annotations": 5, "audit_rows": 2, **NOTHING_IS_LOST, "not_taken_over": 1}
    assert said == expected
    with closing(sqlite3.connect(tmp_path / "new")) as db:
        assert db.execute("SELECT count(*) FROM observations WHERE note=ssid").fetchone() == (5,)


ADDRESS = "02:00:00:00:00:01"


def test_the_audit_log_names_the_observation_that_it_named_before(old):
    def named(path: Path) -> list[tuple[str, int, str]]:
        with closing(sqlite3.connect(path)) as db:
            return db.execute(
                "SELECT upload_id,source_row,details_json FROM audit_log "
                "JOIN observations ON observations.id=target_id "
                "WHERE target_type='observation' ORDER BY audit_log.id"
            ).fetchall()

    def ids(path: Path) -> list[tuple[str]]:
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT target_id FROM audit_log ORDER BY id").fetchall()

    # Also where somebody has taken the review back since.
    _change(old, "UPDATE observations SET note='' WHERE source_row%5=0")
    before, numbers = named(old), ids(old)
    assert _take_over(old)[0]["audit_rows"] == len(before) == OF_ALL // 6
    new = old.with_name("new")
    assert named(new) == before and ids(new) != numbers


def test_an_entry_about_an_observation_that_is_gone_says_so_for_good(old):
    new = old.with_name("new")
    _change(old, _entry("x"), _entry(-1))
    _forget(new, 1)

    def entries(path: Path) -> list[tuple[str, dict[str, object]]]:
        with closing(sqlite3.connect(path)) as db:
            rows = db.execute("SELECT target_id,details_json FROM audit_log ORDER BY id").fetchall()
        return [(target, json.loads(details)) for target, details in rows]

    assert _take_over(old)[0]["uploads_lost"] == 1
    first = entries(new)
    of_gone = [entry for entry in first if entry[1].get("index") == "replaced"]
    assert len(of_gone) == ROWS // 6 and all(entry[1]["note"] is True for entry in of_gone)
    # What names no observation stays as it is.
    assert [entry[0] for entry in first[-2:]] == ["x", "-1"]

    # The numbers in them are those of other observations by now. Made anew once more,
    # nothing is made of that.
    again = old.with_name("again")
    database = _index(again)
    assert database.take_over_sync(new, CUTOFF)["audit_rows"] == len(first)
    now = [entry for entry in entries(again) if entry[1].get("index") == "replaced"]
    assert now == of_gone


@pytest.mark.parametrize("given", [2**50, 3])
def test_a_counter_beyond_belief_is_not_believed(old, given):
    """It says how many entries the audit log had."""
    _change(old, f"UPDATE sqlite_sequence SET seq={given} WHERE name='audit_log'")
    said, _ = _take_over(old)
    expected = {"annotations": OF_ALL, "audit_rows": OF_ALL // 6}
    assert said == {**expected, **NOTHING_IS_LOST, "parts_unread": 1}


def test_a_number_of_what_was_deleted_that_cannot_be_read_is_none(old):
    """The entries that retention deleted are not said to be lost, nor that all are there."""
    deleted = "DELETE FROM audit_log WHERE id<=20"
    _change(old, deleted, f"INSERT INTO meta VALUES('{salvage.AUDIT_DELETED}','20')")
    expected = {"annotations": OF_ALL, "audit_rows": OF_ALL // 6 - 20, **NOTHING_IS_LOST}
    assert _take_over(old)[0] == expected
    _wreck(old, "meta", 0)
    _index(old.with_name("again"), range(UPLOADS, 0, -1))
    said = WardriveDatabase(old.with_name("again")).take_over_sync(old, CUTOFF)
    assert said == {**expected, "parts_unread": 1}


def test_an_upload_whose_time_was_up_is_in_the_audit_log(old):
    _forget(old.with_name("new"), 1, 2)
    _change(old, ("UPDATE uploads SET received_at=? WHERE upload_id=?", (LONG_AGO, _id(1))))
    said, _ = _take_over(old)
    assert said["uploads_lost"] == 1 and said["observations_unread"] == 0
    with closing(sqlite3.connect(old.with_name("new"))) as db:
        ((target, details),) = db.execute(
            "SELECT target_id,details_json FROM audit_log WHERE action='retention_purge'"
        ).fetchall()
    assert target == _id(1)
    sha256 = hashlib.sha256(_drive(range(1, 1 + ROWS))).hexdigest()
    assert json.loads(details) == {"sha256": sha256, "record_count": ROWS}
