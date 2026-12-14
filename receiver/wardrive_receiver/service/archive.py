"""The raw upload archive: every accepted payload, exactly as it arrived.

Layout, which ``WardriveDatabase.restore_archive_sync`` reads back:

    <root>/incoming/<YYYY-MM-DD>/<upload id>/payload.<ext>
    <root>/incoming/<YYYY-MM-DD>/<upload id>/metadata.json
    <root>/staging/<upload id>/            work in progress, never indexed

An upload is written under ``staging/``, flushed to disk and renamed into
``incoming/`` in one step, so the index never sees half an upload. ``staging/``
is on the same filesystem (the rename must be atomic) and outside
``incoming/`` (recovery globs ``incoming/*/*``, and pathlib globs match hidden
directories).

Blocking file I/O throughout: call from a worker thread.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from .state import fsync_directory

PAYLOAD_EXTENSIONS = {"json": "json", "csv": "csv", "biscuit_stream": "txt"}


class ArchiveStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._incoming = root / "incoming"
        self._staging = root / "staging"

    def prepare_sync(self) -> None:
        """Create the directories and discard work a crash left in ``staging/``."""
        for directory in (self.root, self._incoming):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Owner only, even where the directory already existed more open.
            os.chmod(directory, stat.S_IRWXU)
        # Nothing under staging/ was ever acknowledged to a sender or indexed.
        shutil.rmtree(self._staging, ignore_errors=True)
        self._staging.mkdir(mode=0o700)

    def size_bytes_sync(self) -> int:
        """Measure the archive once. The running total is kept by the caller."""
        total = 0
        for directory, _subdirectories, files in os.walk(self._incoming):
            for name in files:
                try:
                    total += os.lstat(os.path.join(directory, name)).st_size
                except OSError:
                    continue
        return total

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
        encoded_metadata = json.dumps(metadata, ensure_ascii=False, indent=2).encode("utf-8")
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

    def remove_sync(self, relative: str) -> None:
        """Delete one archived upload, by the relative path ``write_sync`` returned."""
        target = (self.root / relative).resolve()
        if self._incoming.resolve() not in target.parents:
            raise ValueError("archive path escapes the archive")
        shutil.rmtree(target, ignore_errors=True)
