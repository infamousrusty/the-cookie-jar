"""The raw upload archive: every accepted payload, exactly as it arrived.

Layout, which ``WardriveDatabase.restore_archive_sync`` reads back:

    <root>/incoming/<YYYY-MM-DD>/<upload id>/payload.<ext>
    <root>/incoming/<YYYY-MM-DD>/<upload id>/metadata.json
    <root>/staging/<upload id>/            work in progress, never indexed
    <root>/quarantine/<time>-<name>/       could not be read or indexed

An upload is written under ``staging/``, flushed to disk and renamed into
``incoming/`` in one step, so the index never sees half an upload. Removal is
the same move in reverse: one rename out of ``incoming/``, then deletion, so a
crash cannot leave half an upload where recovery would find it. ``staging/``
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
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .state import fsync_directory

PAYLOAD_EXTENSIONS = {"json": "json", "csv": "csv", "biscuit_stream": "txt"}

_UPLOAD_ID = re.compile(r"[0-9a-f]{32}")
_QUARANTINE_STAMP = "%Y%m%dT%H%M%SZ"
# metadata.json is written by this service and is a few hundred bytes, or up to 130 KiB
# where an export says a lot about itself. Earlier releases kept all of that, whatever
# its length, so a larger one is read too, and only what no release would have written
# for a drive is not read into memory.
_MAX_METADATA_BYTES = 64 * 1024 * 1024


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
        for directory in (self.root, self._incoming, self._quarantine):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Owner only, even where the directory already existed more open.
            os.chmod(directory, stat.S_IRWXU)
        # Nothing under staging/ was ever acknowledged to a sender or indexed.
        shutil.rmtree(self._staging, ignore_errors=True)
        self._staging.mkdir(mode=0o700)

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
        """Archive one upload. Return its path relative to the root and its size."""
        extension = PAYLOAD_EXTENSIONS[payload_format]
        encoded_metadata = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
        day = self._incoming / received_at.strftime("%Y-%m-%d")
        final = day / upload_id
        staged = self._staging / upload_id
        try:
            staged.mkdir(mode=0o700)
            self._write_file(staged / f"payload.{extension}", payload)
            self._write_file(staged / "metadata.json", encoded_metadata)
            fsync_directory(staged)
            day.mkdir(mode=0o700, exist_ok=True)
            # rename(2) onto an existing non-empty directory fails, so an
            # upload id can never silently replace an archived upload.
            os.rename(staged, final)
            fsync_directory(day)
            fsync_directory(self._incoming)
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

    def payload_path_sync(self, relative: str) -> Path | None:
        """The archived payload file of one upload, or ``None``.

        ``relative`` is the path ``write_sync`` returned. ``None`` means there
        is no intact payload to hand out: the entry is gone, is not a
        directory, holds no payload or more than one, or the payload is not a
        regular file. Symbolic links are never followed, so nothing outside the
        archive can be served on the index's word.
        """
        try:
            target = self._confined(relative)
        except ValueError:
            return None
        unresolved = self.root / relative
        if unresolved.is_symlink() or not target.is_dir():
            return None
        payloads = sorted(target.glob("payload.*"))
        if len(payloads) != 1:
            return None
        payload = payloads[0]
        if payload.is_symlink() or not payload.is_file():
            return None
        return payload

    def remove_sync(self, relative: str) -> int:
        """Delete one archived upload. Return the bytes it occupied.

        ``relative`` is the path ``write_sync`` returned. The upload leaves
        ``incoming/`` in a single rename and is deleted from ``staging/``, which
        is emptied at every start, so an interrupted removal cannot leave a
        partial upload for recovery to index. A deletion that fails raises
        ``OSError``: the caller must not report data as gone when it is not.
        """
        target = self._confined(relative)
        if not target.exists():
            return 0
        freed = _tree_bytes(target)
        doomed = self._staging / f"removed-{secrets.token_hex(8)}"
        os.rename(target, doomed)
        fsync_directory(target.parent)
        shutil.rmtree(doomed)
        return freed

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
        moment = (now or datetime.now(UTC)).astimezone(UTC)
        name = re.sub(r"[^A-Za-z0-9._-]", "_", entry.name)[:64] or "entry"
        target = self._quarantine / f"{moment.strftime(_QUARANTINE_STAMP)}-{name}"
        while target.exists():
            target = target.with_name(f"{target.name}-{secrets.token_hex(2)}")
        target.mkdir(mode=0o700)
        os.rename(entry, target / "entry")
        self._write_file(
            target / "quarantine.json",
            json.dumps(
                {
                    "reason": reason,
                    "quarantined_at": moment.isoformat(),
                    "original": str(entry.relative_to(self.root)).replace(os.sep, "/"),
                },
                indent=2,
            ).encode("utf-8"),
        )
        fsync_directory(self._quarantine)
        return target

    def quarantine_invalid_sync(self, now: datetime | None = None) -> dict[str, int]:
        """Quarantine every entry recovery could not index. Return counts by reason."""
        reasons: dict[str, int] = {}
        for entry in self.entries_sync():
            reason = inspect_upload(entry)
            if reason is not None:
                self.quarantine_sync(entry, reason, now)
                reasons[reason] = reasons.get(reason, 0) + 1
        return reasons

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
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink(missing_ok=True)
            except OSError:
                failed += 1
                continue
            expired += 1
        return expired, failed

    def quarantine_summary_sync(self) -> tuple[int, int]:
        """Return (entries, bytes) currently in quarantine."""
        entries = list(self._quarantine.iterdir())
        return len(entries), _tree_bytes(self._quarantine)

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
