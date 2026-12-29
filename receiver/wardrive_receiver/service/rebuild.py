"""Make the index anew from the archive, beside the one that is in use.

The archive holds every upload as it arrived, with what people wrote on it, so the index can
be made again: when it is damaged, or to get rid of the empty pages of a file that was much
larger once. What only the old index has is taken over as far as that can be read
(``WardriveDatabase.take_over_sync``).

Two names stand beside the index while that is done. ``<index>.new`` is being written, and
is thrown away at the next start. ``<index>.ready`` is whole, and only has to take the
index's place: a start finishes that if it was cut off (:func:`settle_sync`).

Blocking file I/O throughout: call from a worker thread. The caller sees to it that nothing
else writes to the index or to the archive meanwhile.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from ..database import WardriveDatabase
from ..files import fsync_directory
from ..notes import FILE, is_written_on
from .archive import ArchiveStore, inspect_upload

_LOGGER = logging.getLogger(__name__)


def _beside(index: Path, suffix: str) -> Path:
    return index.with_name(index.name + suffix)


def discard_sync(index: Path) -> None:
    """Delete an index that was never finished."""
    for suffix in (".new", ".new-wal", ".new-shm", ".new-journal"):
        _beside(index, suffix).unlink(missing_ok=True)


def _replace_sync(index: Path, archive: ArchiveStore) -> None:
    """Put the finished index in the place of the old one, which goes into the quarantine."""
    if index.exists():
        archive.set_index_aside_sync(index)
    # A log belongs to the file that it was written for. The new one has none.
    for suffix in ("-wal", "-shm"):
        _beside(index, suffix).unlink(missing_ok=True)
    os.replace(_beside(index, ".ready"), index)
    fsync_directory(index.parent)


def settle_sync(index: Path, archive: ArchiveStore) -> None:
    """At the start: finish a replacement that was cut off, and drop half an index."""
    discard_sync(index)
    if _beside(index, ".ready").exists():
        archive.prepare_sync()
        _replace_sync(index, archive)
        _LOGGER.warning("an index that had been made anew has taken the place of the old one")


class Rebuild:
    """One run. The methods are called in the order in which they stand here."""

    def __init__(
        self, index: Path, archive: ArchiveStore, lookup_lists: list[dict[str, Any]]
    ) -> None:
        self._index = index
        self._archive = archive
        self._lookup_lists = lookup_lists
        self._database: WardriveDatabase | None = None
        self._entries: Iterator[Path] = iter(())
        self.uploads = 0
        self.done = 0
        # Those of them that never can be indexed, and those that could not be read now.
        self.failed = 0
        self.unreadable = 0
        # What people wrote, by the files, on observations that there are not any more.
        self._unplaced = 0

    def begin_sync(self) -> None:
        # An earlier run can have failed at the very end, with the old index moved away.
        settle_sync(self._index, self._archive)
        self._database = WardriveDatabase(
            _beside(self._index, ".new"), lookup_lists=self._lookup_lists
        )
        self._database.initialize_sync()
        entries = [entry for entry in self._archive.entries_sync() if not inspect_upload(entry)]
        # Of two entries of one upload, the one that people wrote on is indexed.
        entries.sort(key=lambda entry: not is_written_on(entry))
        self.uploads = len(entries)
        self._entries = iter(entries)

    def _begun(self) -> WardriveDatabase:
        if self._database is None:
            raise RuntimeError("the new index has not been begun")
        return self._database

    def index_some_sync(self, seconds: float) -> bool:
        """Index uploads for so long, and one at least. Return whether all are done."""
        database = self._begun()
        until = time.monotonic() + seconds
        for entry in self._entries:
            try:
                unplaced = database.index_entry_sync(self._archive.root, entry)
                if unplaced is None:
                    self.failed += 1
                else:
                    self._unplaced += unplaced
            except OSError as err:
                # One bad place on the disk is not to cost all the others. Every start
                # tries this one again.
                self.unreadable += 1
                _LOGGER.error(
                    "archived upload not indexed, it cannot be read: path=%s error=%s",
                    entry.relative_to(self._archive.root),
                    err.strerror,
                )
            self.done += 1
            if time.monotonic() >= until:
                return False
        return True

    def take_over_sync(self, cutoff: datetime, are_devices_kept: bool = False) -> dict[str, int]:
        database = self._begun()
        if not self._index.exists():
            # Nobody can say what was in it.
            taken = {"parts_unread": 1, "annotations": database.annotated_sync()}
        else:
            # One that cannot be read was moved aside when its upload was indexed.
            written_on = {e for e in self._archive.entries_sync() if is_written_on(e)}
            filed = {entry.name for entry in written_on if (entry / FILE).is_file()}
            in_doubt = {entry.name for entry in written_on} - filed
            taken = database.take_over_sync(self._index, cutoff, filed, in_doubt)
            if are_devices_kept and not database.remember_devices_sync(self._index, cutoff):
                taken["parts_unread"] += 1
        return {**taken, "not_taken_over": taken.get("not_taken_over", 0) + self._unplaced}

    def finish_sync(self) -> None:
        """Put the new index in the place of the old one, if it is whole and in its file."""
        database = self._begun()
        if not database.empty_log_sync():
            raise sqlite3.DatabaseError("the end of the new index is not in its file")
        if (problem := database.look_over_sync()) != "ok":
            raise sqlite3.DatabaseError(f"the new index is damaged: {problem}")
        ready = _beside(self._index, ".ready")
        new = _beside(self._index, ".new")
        with new.open("rb") as handle:
            os.fsync(handle.fileno())
        try:
            os.replace(new, ready)
            fsync_directory(self._index.parent)
            _replace_sync(self._index, self._archive)
        except BaseException:
            # The old one stays in use, if it is still there. If it is not, the next
            # start finishes this.
            if self._index.exists():
                ready.unlink(missing_ok=True)
            raise
