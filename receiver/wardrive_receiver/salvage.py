"""Take over from an old index what is in no upload, also where its file is damaged.

The audit log is only in the index, and so is what people wrote on the observations of an
upload that has no file with that beside it (:mod:`notes`): one from an earlier release, if
this one has never opened the index. Most of it can still be read from a damaged file, if
two things are not relied on. One is the number of a row. It may be what is damaged, so the
rows are read in the order in which they lie in the file, whatever their numbers say, and
what an observation says of itself tells which one it is. The other is that a file says when
something is missing: a page can be wrong in a way that SQLite does not notice, and just
has fewer rows then. So what was read is counted, and compared with what should be there.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection, Iterator
from datetime import UTC, datetime
from typing import Any

from .notes import (
    ALL_FILED,
    ANNOTATED_SQL,
    WRITTEN,
    Finder,
    how_many,
    is_annotated,
    line_of,
    mark,
    say_all_filed,
)

# Places in which a table cannot be read, before nothing more is expected of it.
MAX_GAPS = 10_000
# More observations than any release has taken in one upload.
_MAX_ROWS = 10_000_000

_FIRST, _LAST = -(2**63), 2**62
# An error message that quotes the damaged text of a table's definition cannot be read either.
_UNREADABLE = (sqlite3.DatabaseError, UnicodeDecodeError)
_UPLOAD_ID = re.compile(r"[0-9a-fA-F]{32}")
_ROW_NUMBER = re.compile(r"[1-9][0-9]{0,17}")

# What the index keeps for this module, in ``meta``: how many entries of the audit log were
# deleted.
AUDIT_DELETED = "audit_deleted"
# The version of the index since which what people write is in files as well. One with a
# lower version has been written to by a release that does not know them.
_FILES_SINCE = 10

_AUDIT_COLUMNS = "created_at,action,target_type,target_id,details_json"
_OBSERVATION_COLUMNS = (
    "upload_id,source_row,mac,review_status,note,map_excluded,"
    f"CASE WHEN {ANNOTATED_SQL} THEN raw_json END"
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


def _kept(source: sqlite3.Connection, key: str) -> int | None:
    """A number that the index keeps for this module, 0 for none, or ``None``: unreadable."""
    try:
        row = source.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return int(row[0]) if row else 0
    except (*_UNREADABLE, ValueError):
        return None


def take_over(
    source: sqlite3.Connection,
    db: sqlite3.Connection,
    cutoff: datetime,
    states: Collection[str],
    filed: Collection[str] = (),
    in_doubt: Collection[str] = (),
) -> dict[str, int]:
    """Put into the new index ``db`` what only the old one, ``source``, has. Return counts.

    ``annotations`` counts all observations of the new index that something is written on,
    and ``observations_unread`` those of the old one of which nobody can say whether it had
    something that is in no file.
    ``uploads_lost`` counts the uploads that only the old one has. One that was received
    before ``cutoff`` is not lost: its time was up, and the audit log says so.
    ``states`` are the review states there are, and ``filed`` the uploads with a file that
    says what is written on them. That was written before the index said so, and counts,
    unless the old index was written to alone (:func:`notes.ahead`). Those ``in_doubt``
    have a file that cannot be read, so only the old index can say what was in it.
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
    finder: Finder | None = None
    numbers: dict[int, int | None] = {}
    written_on = set()
    for _, *entry in Scan(source, "audit_log", _AUDIT_COLUMNS):
        if (number := _observation_in(tuple(entry))) is not None:
            numbers[number] = None
            if entry[1] == WRITTEN:
                written_on.add(number)
    all_filed = (_kept(source, "schema_version") or 0) >= _FILES_SINCE
    all_filed = all_filed and _kept(source, ALL_FILED) == 1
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
        is_filed = upload_id in filed
        if is_filed:
            # Also that something was taken back is news, if the file does not know it.
            is_news = not all_filed and (is_reviewed or number in written_on)
        else:
            is_news = is_reviewed
        if not is_news and number not in numbers:
            continue
        if raw_json is None:
            query = "SELECT raw_json FROM observations WHERE rowid=?"
            try:
                raw_json = (source.execute(query, (number,)).fetchone() or (None,))[0]
            except _UNREADABLE:
                raw_json = None
        if finder is None or finder.upload_id != upload_id:
            finder = Finder(db, upload_id)
        now = finder.find(row, line_of(raw_json), mac)
        if number in numbers:
            numbers[number] = now
        if not is_news:
            continue
        if now is None or state not in states:
            taken["not_taken_over"] += is_reviewed
            continue
        if is_filed and number not in written_on and is_annotated(db, now):
            continue
        mark(db, now, state, str(note or ""), bool(is_off_map))
    taken["annotations"] = how_many(db)
    taken["observations_unread"] = sum(
        len(rows) - 1 - sum(rows)
        for upload_id, rows in seen.items()
        if not all_filed or upload_id in in_doubt
    )
    # Until the new index was compared with the files, and is in its place.
    say_all_filed(db, False)

    # -- the audit log. What was deleted from it is counted, so its numbers have no other holes.
    audit = Scan(source, "audit_log", _AUDIT_COLUMNS)
    insert = f"INSERT OR IGNORE INTO audit_log({_AUDIT_COLUMNS}) VALUES(?,?,?,?,?)"  # nosec B608 - a constant
    read: set[int] = set()
    for number, *entry in audit:
        if number in read:
            continue
        read.add(number)
        added = db.execute(insert, _entry_now(tuple(entry), numbers)).rowcount  # nosemgrep
        taken["audit_rows" if added else "not_taken_over"] += 1
    deleted = _kept(source, AUDIT_DELETED)
    expected = -1 if audit.given is None or deleted is None else audit.given - deleted
    if len(read) <= expected <= len(read) + _MAX_ROWS:
        taken["not_taken_over"] += expected - len(read)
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
