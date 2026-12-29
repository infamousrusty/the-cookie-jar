"""The raw upload archive: every accepted payload, exactly as it arrived.

Layout, which ``WardriveDatabase.restore_archive_sync`` reads back:

    <root>/incoming/<YYYY-MM-DD>/<upload id>/payload.<ext>
    <root>/incoming/<YYYY-MM-DD>/<upload id>/metadata.json
    <root>/incoming/<YYYY-MM-DD>/<upload id>/annotations.json
                                           what people wrote on it, if they did (``notes.py``)
    <root>/staging/<upload id>/            work in progress, never indexed
    <root>/quarantine/<time>-<name>/       could not be read or indexed, or an index
                                           that was replaced

An upload is written under ``staging/``, flushed to disk and renamed into
``incoming/`` in one step, so the index never sees half an upload. Removal is
the same move in reverse: one rename out of ``incoming/``, then deletion, so a
crash cannot leave half an upload where recovery would find it. Both can fail
half-way, and can then be tried again: what they left is found by the upload's
id, in ``staging/`` or in ``incoming/``. ``staging/``
and ``quarantine/`` are on the same filesystem (the renames must be atomic) and
outside ``incoming/`` (recovery globs ``incoming/*/*``, and pathlib globs match
hidden directories).

Blocking file I/O throughout: call from a worker thread.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
from collections.abc import Collection
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..files import fsync_directory
from ..notes import is_written_on

PAYLOAD_EXTENSIONS = {
    "json": "json",
    "csv": "csv",
    "biscuit_stream": "txt",
    "cookie_jar_lines": "jsonl",
}

_UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
_QUARANTINE_STAMP = "%Y%m%dT%H%M%SZ"
# What an index that was replaced is called there. No upload has such a name.
_INDEX = "replaced-index"
# metadata.json is written by this service and is a few hundred bytes, or up to 130 KiB
# where an export says a lot about itself. Earlier releases kept all of that, whatever
# its length, so a larger one is read too, and only what no release would have written
# for a drive is not read into memory.
_MAX_METADATA_BYTES = 64 * 1024 * 1024


def _delete(entry: Path) -> None:
    """Delete a file or a folder with all in it. A link is deleted, never followed."""
    if entry.is_dir() and not entry.is_symlink():
        shutil.rmtree(entry)
    else:
        entry.unlink(missing_ok=True)


def _tree_bytes(directory: Path) -> int:
    total = 0
    for parent, _subdirectories, files in os.walk(directory):
        for name in files:
            try:
                total += os.lstat(os.path.join(parent, name)).st_size
            except OSError:
                continue
    return total


def inspect_upload(directory: Path) -> str | None:
    """Return why an archived upload is unusable, or ``None`` if it is intact.

    Intact means recovery can index it: the directory is named by its upload
    id, ``metadata.json`` is a readable object carrying the same id, and there
    is exactly one payload file.
    """
    if directory.is_symlink() or not directory.is_dir():
        return "unexpected_entry"
    if not _UPLOAD_ID.fullmatch(directory.name):
        return "unexpected_entry"
    metadata_path = directory / "metadata.json"
    try:
        if metadata_path.is_symlink() or metadata_path.stat().st_size > _MAX_METADATA_BYTES:
            return "unreadable_metadata"
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unreadable_metadata"
    if not isinstance(metadata, dict):
        return "unreadable_metadata"
    if metadata.get("submission_id") != directory.name:
        return "id_mismatch"
    payloads = list(directory.glob("payload.*"))
    if not payloads:
        return "payload_missing"
    if len(payloads) > 1:
        return "payload_ambiguous"
    return None


class ArchiveStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._incoming = root / "incoming"
        self._staging = root / "staging"
        self._quarantine = root / "quarantine"

    def prepare_sync(self) -> None:
        """Create the directories and discard work a crash left in ``staging/``."""
        for directory in (self.root, self._incoming, self._quarantine, self._staging):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Owner only, even where the directory already existed more open.
            os.chmod(directory, stat.S_IRWXU)
        self.clear_staging_sync()

    def clear_staging_sync(self) -> bool:
        """Discard what a fault left in ``staging/``. Return whether nothing is left.

        Only while no upload is being stored or removed. Nothing in there is in the
        index, and nobody was told that it is kept.
        """
        is_clear = True
        for entry in list(self._staging.iterdir()):
            try:
                _delete(entry)
            except OSError:
                is_clear = False
        return is_clear

    def size_bytes_sync(self) -> int:
        """Measure the archive once. The running total is kept by the caller."""
        return _tree_bytes(self._incoming)

    def entries_sync(self) -> list[Path]:
        """Everything where an archived upload belongs: ``incoming/<day>/<name>``."""
        entries: list[Path] = []
        for day in sorted(self._incoming.iterdir()):
            if day.is_dir() and not day.is_symlink():
                entries.extend(sorted(day.iterdir()))
        return entries

    @staticmethod
    def _write_file(path: Path, data: bytes) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

    def write_sync(
        self,
        upload_id: str,
        received_at: datetime,
        payload_format: str,
        payload: bytes,
        metadata: dict[str, Any],
    ) -> tuple[str, int]:
        """Archive one upload. Return its path relative to the root and its size.

        If it raises, the upload is not in ``incoming/``, unless the disk also refused
        to take it out again: then :meth:`discard_leftover_sync` finds it.
        """
        extension = PAYLOAD_EXTENSIONS[payload_format]
        encoded_metadata = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
        day = self._incoming / received_at.strftime("%Y-%m-%d")
        final = day / upload_id
        staged = self._staging / upload_id
        shutil.rmtree(staged, ignore_errors=True)
        try:
            staged.mkdir(mode=0o700)
            self._write_file(staged / f"payload.{extension}", payload)
            self._write_file(staged / "metadata.json", encoded_metadata)
            fsync_directory(staged)
            day.mkdir(mode=0o700, exist_ok=True)
            # rename(2) onto an existing non-empty directory fails, so an
            # upload id can never silently replace an archived upload.
            os.rename(staged, final)
            try:
                fsync_directory(day)
                fsync_directory(self._incoming)
            except BaseException:
                # It may not outlast a power cut, so the sender is told that it was
                # not stored, and then it must not be there.
                os.rename(final, staged)
                raise
        except BaseException:
            shutil.rmtree(staged, ignore_errors=True)
            raise
        relative = str(final.relative_to(self.root)).replace(os.sep, "/")
        return relative, len(payload) + len(encoded_metadata)

    def _confined(self, relative: str) -> Path:
        # Exactly incoming/<day>/<upload>: never a whole day, never the
        # archive itself, never anything a stored path could be bent towards.
        target = (self.root / relative).resolve()
        if target.parent.parent != self._incoming.resolve():
            raise ValueError("not an archived upload")
        return target

    def folder_sync(self, relative: str) -> Path | None:
        """The folder of an archived upload, or ``None`` if it is not there any more."""
        try:
            folder = self._confined(relative)
        except ValueError:
            return None
        return folder if folder.is_dir() and not (self.root / relative).is_symlink() else None

    def payload_path_sync(self, relative: str) -> Path | None:
        """The archived payload file of one upload, or ``None``.

        ``relative`` is the path ``write_sync`` returned. ``None`` means there
        is no intact payload to hand out: the entry is gone, is not a
        directory, holds no payload or more than one, or the payload is not a
        regular file. Symbolic links are never followed, so nothing outside the
        archive can be served on the index's word.
        """
        target = self.folder_sync(relative)
        if target is None:
            return None
        payloads = sorted(target.glob("payload.*"))
        if len(payloads) != 1:
            return None
        payload = payloads[0]
        if payload.is_symlink() or not payload.is_file():
            return None
        return payload

    def remove_sync(self, relative: str) -> int:
        """Delete one archived upload. Return the bytes it occupied in ``incoming/``.

        ``relative`` is the path ``write_sync`` returned. The upload leaves
        ``incoming/`` in a single rename and is deleted from ``staging/``, so an
        interrupted removal cannot leave a partial upload for recovery to index. A
        deletion that fails raises ``OSError``: the caller must not report data as
        gone when it is not. Asked again, it finishes what is left of the first
        attempt, so no answer without an error is given before all is gone.
        """
        target = self._confined(relative)
        doomed = self._staging / f"removed-{target.name}"
        freed = 0
        if os.path.lexists(target):
            _delete(doomed)
            os.rename(target, doomed)
            # Not before: somebody may be writing on it.
            freed = _tree_bytes(doomed)
        if target.parent.is_dir():
            fsync_directory(target.parent)
        _delete(doomed)
        return freed

    def discard_leftover_sync(self, upload_id: str, payload: bytes) -> bool:
        """Make room for an upload that the index does not have. Whether there was any need.

        What stands under its id is from an earlier attempt that failed and could not be
        taken back, or that could not be indexed at the start. The same file again is
        deleted, because it is about to be stored. Another one is set aside: its sender
        may have been told that it was accepted. So is one that somebody wrote on.
        """
        leftovers = sorted(self._incoming.glob(f"*/{upload_id}"))
        for entry in leftovers:
            relative = str(entry.relative_to(self.root)).replace(os.sep, "/")
            stored = self.payload_path_sync(relative)
            is_the_same = stored is not None and stored.read_bytes() == payload
            if is_the_same and not is_written_on(entry):
                self.remove_sync(relative)
            else:
                self.quarantine_sync(entry, "replaced")
        return bool(leftovers)

    def quarantine_sync(self, entry: Path, reason: str, now: datetime | None = None) -> Path:
        """Move an unusable entry out of ``incoming/`` and record why.

        Nothing is deleted here: the entry may be the only copy of an upload a
        sender was told had been accepted. It is set aside with its own expiry
        (``expire_quarantine_sync``) instead of being kept for ever or silently
        dropped.
        """
        # Judged by where the entry is, not by where it points: a symbolic
        # link planted in the archive is moved as a link, never followed.
        if entry.parent.resolve().parent != self._incoming.resolve():
            raise ValueError("not an archive entry")
        original = str(entry.relative_to(self.root)).replace(os.sep, "/")
        return self._set_aside(entry, original, reason, now)

    def set_index_aside_sync(self, index: Path) -> Path:
        """Move an index that is about to be replaced into the quarantine, with its log.

        It holds what people wrote about the uploads, and the replacement may not have
        been able to take over all of that. It expires like the rest in there.
        """
        target = self._set_aside(index, index.name, "index_replaced", name=_INDEX)
        log = index.with_name(index.name + "-wal")
        if log.exists():
            os.rename(log, target / "entry-wal")
        return target

    def _set_aside(
        self,
        entry: Path,
        original: str,
        reason: str,
        now: datetime | None = None,
        name: str = "",
    ) -> Path:
        moment = (now or datetime.now(UTC)).astimezone(UTC)
        name = name or re.sub(r"[^A-Za-z0-9._-]", "_", entry.name)[:64] or "entry"
        target = self._quarantine / f"{moment.strftime(_QUARANTINE_STAMP)}-{name}"
        while target.exists():
            target = target.with_name(f"{target.name}-{secrets.token_hex(2)}")
        note = {"reason": reason, "quarantined_at": moment.isoformat(), "original": original}
        try:
            target.mkdir(mode=0o700)
            self._write_file(target / "quarantine.json", json.dumps(note, indent=2).encode("utf-8"))
            os.rename(entry, target / "entry")
        except BaseException:
            shutil.rmtree(target, ignore_errors=True)
            raise
        # If a power cut takes the move back, the next start finds the entry again.
        with suppress(OSError):
            fsync_directory(self._quarantine)
            fsync_directory(entry.parent)
        return target

    def expire_sync(self, cutoff: datetime, held: Collection[str] = ()) -> tuple[int, int, int]:
        """Delete the uploads received before ``cutoff``, when there is no index to ask.

        Those in ``held`` stay.

        Return (uploads deleted, bytes freed, uploads that could not be deleted). Goes by
        when the upload says that it was received, or else by the day it is filed under,
        once that day is over. What is no upload, such as a link, is not touched: it is
        set aside when there is an index again.
        """
        expired = freed = failed = 0
        for entry in self.entries_sync():
            if not _UPLOAD_ID.fullmatch(entry.name) or entry.is_symlink():
                continue
            if entry.name in held or self._received_at(entry) >= cutoff:
                continue
            try:
                freed += self.remove_sync(str(entry.relative_to(self.root)))
            except OSError:
                failed += 1
                continue
            expired += 1
        return expired, freed, failed

    @staticmethod
    def _received_at(entry: Path) -> datetime:
        try:
            metadata = json.loads((entry / "metadata.json").read_text(encoding="utf-8"))
            moment = datetime.fromisoformat(metadata["received_at"])
            return moment if moment.tzinfo else moment.replace(tzinfo=UTC)
        except (OSError, ValueError, TypeError, KeyError):
            pass
        try:
            day = datetime.strptime(entry.parent.name, "%Y-%m-%d").replace(tzinfo=UTC)
        except ValueError:
            return datetime.max.replace(tzinfo=UTC)
        return day + timedelta(days=1)

    def invalid_sync(self) -> list[tuple[Path, str]]:
        """Every entry that recovery could not index, and why."""
        found = ((entry, inspect_upload(entry)) for entry in self.entries_sync())
        return [(entry, reason) for entry, reason in found if reason is not None]

    @staticmethod
    def _quarantined_at(entry: Path) -> datetime:
        try:
            stamp = datetime.strptime(entry.name.split("-", 1)[0], _QUARANTINE_STAMP)
            return stamp.replace(tzinfo=UTC)
        except ValueError:
            # Not a name this service wrote. Fall back to when it appeared.
            return datetime.fromtimestamp(entry.lstat().st_mtime, UTC)

    def expire_quarantine_sync(self, cutoff: datetime) -> tuple[int, int]:
        """Delete quarantined entries set aside before ``cutoff``.

        Return (deleted, could not be deleted). One entry that will not go
        does not stop the others from being deleted.
        """
        expired = 0
        failed = 0
        for entry in sorted(self._quarantine.iterdir()):
            try:
                if self._quarantined_at(entry) >= cutoff:
                    continue
                _delete(entry)
            except OSError:
                failed += 1
                continue
            expired += 1
        return expired, failed

    def quarantine_summary_sync(self) -> tuple[int, int]:
        """Return how many uploads are in quarantine, and the bytes of all that is there.

        An index that was replaced is there as well, and is no upload.
        """
        uploads = [entry for entry in self._quarantine.iterdir() if _INDEX not in entry.name]
        return len(uploads), _tree_bytes(self._quarantine)

    def prune_empty_days_sync(self) -> None:
        """Remove day directories that retention has emptied."""
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        for day in self._incoming.iterdir():
            # Never today's: an upload may be about to be renamed into it.
            if day.name == today or day.is_symlink() or not day.is_dir():
                continue
            try:
                day.rmdir()
            except OSError:
                continue
