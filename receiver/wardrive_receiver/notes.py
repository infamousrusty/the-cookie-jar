"""What people wrote on the observations of an upload, in a file beside it.

Everything else in the index can be made again from the archive. A note, a review state and
what was taken off the map cannot, so they are kept in ``annotations.json`` in the folder of
the upload as well, and go into every index that is made from the archive. The file is
written before the index says so, holds all that is written on the upload, and goes with it.

An observation has no name of its own: a new index gives it another number, and a newer
release may leave out records that stood before it. So the file says which one is meant in
the terms of the upload: its place among the observations, the line it is from, where a file
has lines, and its address. :class:`Finder` finds it again. It never takes one with another
address: a note about one device is not put on another.
"""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import stat
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .files import fsync_directory, replace_file
from .models import as_device_address

FILE = "annotations.json"
# What one is called that could not be read, so that it is not written over. If there is one
# already, the name of the next has a random part.
UNREADABLE = "annotations.unreadable.json"
_FORMAT = 1

# The index says in ``meta`` whether (1) the files have all that it has.
ALL_FILED = "annotations_filed"
# In the audit log: somebody wrote on an observation, or took something back.
WRITTEN = "update_observation"

REVIEW_STATES = frozenset({"new", "reviewed", "interesting", "ignored"})

# The condition is that of a database index too: see ``schema.py`` before changing it.
ANNOTATED_SQL = "(review_status<>'new' OR note<>'' OR map_excluded<>0)"


class AnnotationsUnreadable(Exception):
    """There was a file, and it is not what this release writes."""

    def __init__(self, why: str, moved_to: str) -> None:
        super().__init__(why)
        self.moved_to = moved_to


@dataclass(frozen=True, slots=True)
class Annotation:
    """What is written on one observation."""

    row: int  # its place among the observations of the upload
    line: int | None  # the line of the file that it is from
    mac: str | None  # as this release makes it: see ``_address``
    review_status: str
    note: str
    map_excluded: bool


def line_of(raw_json: object) -> int | None:
    """The line of its file that an observation is from, where a file has lines."""
    try:
        raw = json.loads(str(raw_json))
    except ValueError:
        return None
    line = raw.get("_source_row_number") if isinstance(raw, dict) else None
    return line if type(line) is int else None


def _address(mac: object) -> str | None:
    """An address as this release makes it.

    Up to 1.0.0-alpha.9 one was stored with the white space that it had in its file, and up
    to 1.0.0-alpha.10 with hyphens or without separators where the file had it so.
    """
    return as_device_address(mac) if isinstance(mac, str) else None


class Finder:
    """Finds observations of one upload in the index, whatever their numbers are now."""

    def __init__(self, db: sqlite3.Connection, upload_id: str) -> None:
        self.upload_id = upload_id
        self._db = db
        self._by_line: dict[int, list[tuple[str | None, int]]] | None = None

    def find(self, row: object, line: int | None, mac: object) -> int | None:
        """The number of the one from this line, with this address; or ``None``.

        It is looked for in its place first. An earlier release may have made observations
        of lines that are left out now, so that all after them have another one. What was
        written on one that is left out is about none of the others, also not of the same
        device: they can have notes of their own.
        """
        mac = _address(mac)
        found = self._db.execute(
            "SELECT id,mac,raw_json FROM observations WHERE upload_id=? AND source_row=?",
            (self.upload_id, row),
        ).fetchone()
        if found is not None and _address(found[1]) == mac and line_of(found[2]) == line:
            return int(found[0])
        if line is None:
            return None
        if self._by_line is None:
            self._by_line = {}
            for number, its_mac, raw_json in self._db.execute(
                "SELECT id,mac,raw_json FROM observations WHERE upload_id=?", (self.upload_id,)
            ):
                if (its_line := line_of(raw_json)) is not None:
                    those = self._by_line.setdefault(its_line, [])
                    those.append((_address(its_mac), int(number)))
        those = self._by_line.get(line, [])
        if mac is None and len(those) == 1:
            # An earlier release could not read the address that this one finds in the line.
            return those[0][1]
        return next((number for its_mac, number in those if its_mac == mac), None)


def _of_file(item: Any) -> Annotation:
    row, line, mac = item["row"], item.get("line"), item.get("mac")
    note, state, is_off_map = item["note"], item["review_status"], item["map_excluded"]
    if not (
        type(row) is int
        and 0 < row < 2**63
        and (line is None or type(line) is int)
        and (mac is None or isinstance(mac, str))
        and isinstance(note, str)
        and state in REVIEW_STATES
        and isinstance(is_off_map, bool)
    ):
        raise ValueError("an entry is not one of this release")
    # Half a surrogate pair is no text that the index can take: UnicodeEncodeError.
    f"{mac}{note}".encode()
    return Annotation(row, line, _address(mac), state, note, is_off_map)


def is_written_on(folder: Path) -> bool:
    """Whether there is a file with what people wrote, readable or not."""
    return any(folder.glob("annotations*"))


def _move_aside(folder: Path) -> str:
    name = UNREADABLE
    if os.path.lexists(folder / name):
        name = f"{UNREADABLE.removesuffix('.json')}-{secrets.token_hex(4)}.json"
    os.replace(folder / FILE, folder / name)
    return name


def read(folder: Path) -> list[Annotation]:
    """What the file in the folder of an upload says; nothing if there is none.

    One that cannot be read is moved aside, so that nothing is written over it, and
    :class:`AnnotationsUnreadable` says so.
    """
    path = folder / FILE
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("a link is not followed, and nothing else is a file")
        document = json.loads(path.read_bytes())
        if document["version"] != _FORMAT:
            raise ValueError("another version")
        return [_of_file(item) for item in document["observations"]]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as err:
        raise AnnotationsUnreadable(type(err).__name__, _move_aside(folder)) from err


def _size(path: Path) -> int:
    try:
        return path.lstat().st_size
    except FileNotFoundError:
        return 0


def write(folder: Path, annotations: Iterable[Annotation]) -> int:
    """Make the file say this, durably. Return by how many bytes the folder grew.

    There is no file where nothing is written on an upload. If this raises, the file is as
    it was, or as it was to be.
    """
    path = folder / FILE
    before = _size(path)
    items = [
        {
            "row": item.row,
            "line": item.line,
            "mac": item.mac,
            "review_status": item.review_status,
            "note": item.note,
            "map_excluded": item.map_excluded,
        }
        for item in sorted(annotations, key=lambda item: item.row)
    ]
    if items:
        document = {"version": _FORMAT, "observations": items}
        replace_file(path, json.dumps(document, separators=(",", ":")).encode("ascii"))
    elif before:
        path.unlink(missing_ok=True)
        fsync_directory(folder)
    return _size(path) - before


# -- in the index


_COLUMNS = "source_row,raw_json,mac,review_status,note,map_excluded"


def _of_row(row: Iterable[Any]) -> Annotation:
    place, raw_json, mac, state, note, is_off_map = row
    return Annotation(place, line_of(raw_json), _address(mac), state, note, bool(is_off_map))


def of_upload(db: sqlite3.Connection, upload_id: str) -> list[Annotation]:
    """What the index says is written on the observations of an upload.

    The database index only says where to look. Whether something is written there, and
    whether it is one of this upload, is asked of the table.
    """
    where = f"WHERE upload_id=? AND {ANNOTATED_SQL}"
    listed = f"SELECT id FROM observations INDEXED BY idx_obs_annotated {where}"  # nosec B608 - constants
    rows = db.execute(
        f"SELECT {_COLUMNS} FROM observations NOT INDEXED "  # nosec B608 - constants
        f"WHERE id IN ({listed}) AND upload_id=? AND {ANNOTATED_SQL} ORDER BY source_row",
        (upload_id, upload_id),
    )
    return [_of_row(row) for row in rows]


def _on(db: sqlite3.Connection, number: int) -> Annotation | None:
    """What is written on this observation, if anything is."""
    query = f"SELECT {_COLUMNS} FROM observations WHERE id=? AND {ANNOTATED_SQL}"  # nosec B608 - constants
    row = db.execute(query, (number,)).fetchone()  # nosemgrep - constants
    return None if row is None else _of_row(row)


def how_many(db: sqlite3.Connection) -> int:
    """On how many observations of the index something is written."""
    query = f"SELECT COUNT(*) FROM observations INDEXED BY idx_obs_annotated WHERE {ANNOTATED_SQL}"  # nosec B608 - a constant
    return int(db.execute(query).fetchone()[0])  # nosemgrep - a constant


def is_annotated(db: sqlite3.Connection, number: int) -> bool:
    return _on(db, number) is not None


def are_all_filed(db: sqlite3.Connection) -> bool:
    """Whether the files have all that the index has."""
    row = db.execute("SELECT value FROM meta WHERE key=?", (ALL_FILED,)).fetchone()
    return row is not None and row[0] == "1"


def say_all_filed(db: sqlite3.Connection, is_so: bool) -> None:
    value = str(int(is_so))
    db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (ALL_FILED, value))


def ahead(db: sqlite3.Connection) -> set[int]:
    """The observations on which the index is newer than the files, if they differ.

    A file is written before the index says so, and counts. But the index alone is written
    to by an earlier release, and as long as the folder of an upload is away. Then
    ``ALL_FILED`` says that something is in no file, and the audit log which observations
    people have written on.
    """
    if are_all_filed(db):
        return set()
    query = "SELECT DISTINCT target_id FROM audit_log WHERE action=? AND target_type='observation'"
    return {int(row[0]) for row in db.execute(query, (WRITTEN,)) if str(row[0]).isdecimal()}


def mark(
    db: sqlite3.Connection, number: int, review_status: str, note: str, map_excluded: bool
) -> bool:
    """Write this on an observation. Return whether something else was written there."""
    values = (review_status, note, int(map_excluded))
    changed = db.execute(
        "UPDATE observations SET review_status=?,note=?,map_excluded=? "
        "WHERE id=? AND (review_status<>? OR note<>? OR map_excluded<>?)",
        (*values, number, *values),
    )
    return changed.rowcount > 0


def put_back(
    db: sqlite3.Connection,
    upload_id: str,
    written: Iterable[Annotation],
    but_not_on: Collection[int] = (),
) -> tuple[int, list[Annotation]]:
    """Write what the file of an upload says into the index, but not on those (:func:`ahead`).

    Return how many observations that changed, and what no observation was found for.
    """
    finder = Finder(db, upload_id)
    changed = 0
    left = []
    for item in written:
        number = finder.find(item.row, item.line, item.mac)
        if number is None:
            left.append(item)
        elif number not in but_not_on:
            changed += mark(db, number, item.review_status, item.note, item.map_excluded)
    return changed, left


def keep(
    db: sqlite3.Connection,
    upload_id: str,
    folder: Path,
    written: Iterable[Annotation],
    just_now: int | None = None,
) -> int:
    """Make the file of an upload say what the index says. Return by how much it grew.

    ``written`` is what it says now. What that is about an observation which the index does
    not have stays in it. About the others, and about the one that was written on
    ``just_now``, the observation itself is asked, and not only the list of those that have
    something: a database index can be damaged where its table is not, and what it leaves
    out is not to be missing in the file.
    """
    written = set(written)
    finder = Finder(db, upload_id)
    said = {*of_upload(db, upload_id)}
    if just_now is not None and (new := _on(db, just_now)) is not None:
        said.add(new)
    for item in written:
        number = finder.find(item.row, item.line, item.mac)
        now = item if number is None else _on(db, number)
        if now is not None:
            said.add(now)
    if said == written:
        return 0
    try:
        return write(folder, said)
    except FileNotFoundError:
        if folder.is_dir():
            raise
        return 0  # The upload is being deleted.
