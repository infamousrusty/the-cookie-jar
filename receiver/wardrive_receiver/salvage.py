"""Take over from an old index what is in no upload, also where its file is damaged.

What people did is only in the index: review states, notes, what was taken off the map,
and the audit log. Most of that can still be read from a damaged file, if two things are
not relied on. One is the number of a row. It may be what is damaged, so the rows are read
in the order in which they lie in the file, whatever their numbers say, and what an
observation says of itself tells which one it is. The other is that a file says when
something is missing: a page can be wrong in a way that SQLite does not notice, and just
has fewer rows then. So what was read is counted, and compared with what should be there.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

# Places in which a table cannot be read, before nothing more is expected of it.
MAX_GAPS = 10_000
# More observations than any release has taken in one upload.
_MAX_ROWS = 10_000_000

_FIRST, _LAST = -(2**63), 2**62
# An error message that quotes the damaged text of a table's definition cannot be read either.
_UNREADABLE = (sqlite3.DatabaseError, UnicodeDecodeError)
_UPLOAD_ID = re.compile(r"[0-9a-fA-F]{32}")
_ROW_NUMBER = re.compile(r"[1-9][0-9]{0,17}")

_AUDIT_COLUMNS = "created_at,action,target_type,target_id,details_json"
_IS_REVIEWED = "review_status<>'new' OR note<>'' OR map_excluded<>0"
_OBSERVATION_COLUMNS = (
    "upload_id,source_row,mac,review_status,note,map_excluded,"
    f"CASE WHEN {_IS_REVIEWED} THEN raw_json END"
)
# In the details of an audit entry about an observation that is not in the new index, so
# that nobody takes its number for that of another one.
_OF_THE_OLD_INDEX = ("index", "replaced")


class Scan:
    """All rows of a table that can be read, each with its number before it.

    Read in the order of the file. ``gaps`` counts the places that could not be read.
    Where the numbers are out of order, a row behind such a place can come twice.
    """

    def __init__(self, source: sqlite3.Connection, table: str, columns: str) -> None:
        self.gaps = 0
        # The highest number that was ever given, if the file still says so.
        self.given: int | None = None
        self._source = source
        self._table = table
        self._query = f"SELECT rowid,{columns} FROM {table} NOT INDEXED WHERE rowid>=?"  # nosec B608 - both are constants of this module

    def __iter__(self) -> Iterator[tuple[Any, ...]]:
        last = self._last()
        start = _FIRST
        while start <= last:
            reached = max(start, 1) - 1
            try:
                for row in self._source.execute(self._query, (start,)):  # nosemgrep
                    # One that is too high is wrong. The rows after it have theirs.
                    if reached < row[0] <= last:
                        reached = row[0]
                    yield row
            except _UNREADABLE:
                # Python reads one row ahead, so the last one before the fault is missing.
                if (row := self._first_from(reached + 1)) and reached < row[0] <= last:
                    yield row
                    start = row[0] + 1
                    continue
                self.gaps += 1
                if self.gaps > MAX_GAPS:
                    return
                start = self._readable_after(reached, last)
            else:
                return

    def _last(self) -> int:
        """A number that no row is above, unless its own is damaged."""
        try:
            query = "SELECT max(seq) FROM sqlite_sequence WHERE name=?"
            self.given = int(self._source.execute(query, (self._table,)).fetchone()[0] or 0)
            query = f"SELECT max(rowid) FROM {self._table}"  # nosec B608 - as above
            highest = int(self._source.execute(query).fetchone()[0] or 0)  # nosemgrep
        except (*_UNREADABLE, ValueError):
            return _LAST
        return max(highest, self.given)

    def _first_from(self, number: int) -> tuple[Any, ...] | None:
        """The first row from ``number`` on, if it can be read."""
        try:
            row: tuple[Any, ...] | None
            row = self._source.execute(f"{self._query} LIMIT 1", (number,)).fetchone()  # nosemgrep
        except _UNREADABLE:
            return None
        return row

    def _number_from(self, number: int) -> int | None:
        """The first number from this one on that is in use. Raises if there is no telling."""
        query = f"SELECT rowid FROM {self._table} NOT INDEXED WHERE rowid>=? LIMIT 1"  # nosec B608 - as above
        row = self._source.execute(query, (number,)).fetchone()  # nosemgrep
        return None if row is None else int(row[0])

    def _is_readable(self, number: int) -> bool:
        try:
            self._number_from(number)
        except _UNREADABLE:
            return False
        return True

    def _readable_after(self, reached: int, last: int) -> int:
        """From where on there is something to read again, when the row after ``reached`` fails."""
        bad = reached + 1
        try:
            found = self._number_from(bad)
        except _UNREADABLE:
            pass
        else:
            # Its number can be read, and the rest of it cannot.
            return (bad if found is None or not bad <= found <= last else found) + 1
        step = 1
        while (good := bad + step) <= last and not self._is_readable(good):
            bad, step = good, 2 * step
        while good - bad > 1:
            middle = (bad + good) // 2
            if self._is_readable(middle):
                good = middle
            else:
                bad = middle
        return good


def _line_of(raw_json: object) -> object:
    """The line of its file that an observation is from, where a file has lines."""
    try:
        raw = json.loads(str(raw_json))
    except ValueError:
        return None
    return raw.get("_source_row_number") if isinstance(raw, dict) else None


def _same_observation(
    db: sqlite3.Connection, upload_id: str, row: object, mac: object, raw_json: object
) -> int | None:
    """The number in the new index of an observation of the old one, or ``None``.

    That is the one from the same line of the same upload, with the same address. An
    earlier release may have made observations of lines that are left out now, so that all
    after them have another place in the upload.
    """
    line = _line_of(raw_json)
    query = "SELECT id,raw_json FROM observations WHERE upload_id=? AND mac IS ?"
    for number, found in db.execute(f"{query} AND source_row=?", (upload_id, mac, row)):  # nosec B608 - a constant nosemgrep
        if _line_of(found) == line:
            return int(number)
    if line is not None:
        for number, found in db.execute(query, (upload_id, mac)):  # nosemgrep
            if _line_of(found) == line:
                return int(number)
    return None


def _observation_in(entry: tuple[Any, ...]) -> int | None:
    """Which observation of the old index an entry of its audit log is about, if any."""
    *_, target_type, target_id, details = entry
    if target_type != "observation" or not _ROW_NUMBER.fullmatch(str(target_id)):
        return None
    name, value = _OF_THE_OLD_INDEX
    try:
        if json.loads(details)[name] == value:
            return None  # Of one that was replaced before.
    except (TypeError, ValueError, KeyError):
        pass
    return int(target_id)


def _entry_now(entry: tuple[Any, ...], numbers: dict[int, int | None]) -> tuple[Any, ...]:
    """An entry of the audit log with the number that its observation has now."""
    number = _observation_in(entry)
    if number is None:
        return entry
    *start, target_id, details = entry
    if (now := numbers.get(number)) is not None:
        return (*start, str(now), details)
    name, value = _OF_THE_OLD_INDEX
    try:
        details = json.dumps({**json.loads(details), name: value}, separators=(",", ":"))
    except (TypeError, ValueError):
        pass
    return (*start, target_id, details)


def take_over(
    source: sqlite3.Connection, db: sqlite3.Connection, cutoff: datetime, states: set[str]
) -> dict[str, int]:
    """Put into the new index ``db`` what only the old one, ``source``, has. Return counts.

    ``uploads_lost`` counts the uploads that only the old one has. One that was received
    before ``cutoff`` is not lost: its time was up, and the audit log says so.
    ``states`` are the review states there are.
    """
    # One broken letter does not take the rest of the text with it.
    source.text_factory = lambda text: text.decode("utf-8", "replace")
    taken = dict.fromkeys(
        (
            "annotations",
            "audit_rows",
            "not_taken_over",
            "observations_unread",
            "parts_unread",
            "uploads_lost",
        ),
        0,
    )
    # -- what should be there
    uploads = Scan(source, "uploads", "upload_id,received_at,sha256,record_count")
    had = {row[1]: row[2:] for row in uploads if _UPLOAD_ID.fullmatch(str(row[1]))}
    taken["parts_unread"] += uploads.gaps > 0
    held = dict(db.execute("SELECT upload_id,record_count FROM uploads").fetchall())
    seen: dict[str, bytearray] = {}
    for upload_id, count in held.items():
        if upload_id in had:
            of_old = had[upload_id][2]
            is_likely = isinstance(of_old, int) and 0 <= of_old <= _MAX_ROWS
            seen[upload_id] = bytearray((of_old if is_likely else count) + 1)
        else:
            # Either the old index did not have it, or nobody knows.
            seen[upload_id] = bytearray(count + 1 if uploads.gaps else 1)

    # -- what people wrote on the observations
    numbers: dict[int, int | None] = {}
    for _, *entry in Scan(source, "audit_log", _AUDIT_COLUMNS):
        if (number := _observation_in(tuple(entry))) is not None:
            numbers[number] = None
    for number, upload_id, row, mac, state, note, is_off_map, raw_json in Scan(
        source, "observations", _OBSERVATION_COLUMNS
    ):
        rows = seen.get(upload_id)
        if rows is None:
            continue  # Counted with its upload.
        if isinstance(row, int) and 0 < row < len(rows):
            if rows[row]:
                continue
            rows[row] = 1
        is_reviewed = bool(state != "new" or note or is_off_map)
        if not is_reviewed and number not in numbers:
            continue
        if raw_json is None:
            query = "SELECT raw_json FROM observations WHERE rowid=?"
            try:
                raw_json = (source.execute(query, (number,)).fetchone() or (None,))[0]
            except _UNREADABLE:
                raw_json = None
        now = _same_observation(db, upload_id, row, mac, raw_json)
        if number in numbers:
            numbers[number] = now
        if not is_reviewed:
            continue
        if now is None or state not in states:
            taken["not_taken_over"] += 1
            continue
        db.execute(
            "UPDATE observations SET review_status=?,note=?,map_excluded=? WHERE id=?",
            (state, str(note or ""), int(bool(is_off_map)), now),
        )
        taken["annotations"] += 1
    taken["observations_unread"] = sum(len(rows) - 1 - sum(rows) for rows in seen.values())

    # -- the audit log. Nothing is ever deleted from it, so its numbers have no holes.
    audit = Scan(source, "audit_log", _AUDIT_COLUMNS)
    insert = f"INSERT OR IGNORE INTO audit_log({_AUDIT_COLUMNS}) VALUES(?,?,?,?,?)"  # nosec B608 - a constant
    read: set[int] = set()
    for number, *entry in audit:
        if number in read:
            continue
        read.add(number)
        added = db.execute(insert, _entry_now(tuple(entry), numbers)).rowcount  # nosemgrep
        taken["audit_rows" if added else "not_taken_over"] += 1
    if audit.given is not None and len(read) <= audit.given <= len(read) + _MAX_ROWS:
        taken["not_taken_over"] += audit.given - len(read)
    else:
        taken["parts_unread"] += 1

    # -- the uploads that are not there any more
    since = cutoff.astimezone(UTC).isoformat()
    for upload_id, (received_at, sha256, count) in had.items():
        if upload_id in held:
            continue
        if str(received_at) >= since:
            taken["uploads_lost"] += 1
            continue
        details = json.dumps({"sha256": sha256, "record_count": count}, separators=(",", ":"))
        now_iso = datetime.now(UTC).isoformat()
        db.execute(insert, (now_iso, "retention_purge", "upload", upload_id, details))  # nosemgrep
    return taken
