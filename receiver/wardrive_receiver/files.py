"""Files that are replaced whole, and are on the disk when that is said.

Blocking file I/O: call from a worker thread.
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path


def fsync_directory(directory: Path) -> None:
    """Flush a directory entry so a rename survives power loss."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_file(path: Path, data: bytes) -> None:
    """Replace ``path`` with ``data`` so a reader sees the old or the new file.

    The new content is written to a sibling temporary file created with mode
    0600, flushed to disk, then renamed over the target. A crash at any point
    leaves either the previous file or the complete new one, never a torn one.
    What it can leave beside that is found with :func:`leftovers`.
    """
    temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        fsync_directory(path.parent)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def leftovers(path: Path) -> list[Path]:
    """The temporary files of :func:`replace_file` that a crash left beside ``path``."""
    return list(path.parent.glob(f".{path.name}.tmp-*"))
