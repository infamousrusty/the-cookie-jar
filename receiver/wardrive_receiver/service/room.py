"""How much room there is on the disk, and how much of it the receiver leaves alone.

The disk is shared with everything else on the system. The Supervisor makes no backup and
installs no update while less than 2 GB are free, so the receiver stops before that.
"""

from __future__ import annotations

import errno
import shutil
import sqlite3
from pathlib import Path

# What an upload takes for each of its bytes until it is stored: the index of a file is
# about twelve times as large as the file, and stands in the write-ahead log and in the
# index for a moment (measured with drives of 1,000 to 100,000 records).
INDEX_FACTOR = 12
UPLOAD_FACTOR = 2 * INDEX_FACTOR

# So much more than that has to be free, once uploads were refused, until the disk counts
# as no longer full.
MARGIN = 256 * 1024 * 1024

# With less than this the detection modules wait: what they write is not worth the room.
LOOKING = 8 * 1024 * 1024

_NO_ROOM = frozenset({errno.ENOSPC, errno.EDQUOT})
# With less than this SQLite cannot even open an index: it needs a file of 32 KiB beside it.
_NOTHING = 1024 * 1024


def free_bytes(directory: Path) -> int:
    """Bytes that can still be written where ``directory`` is."""
    return shutil.disk_usage(directory).free


def is_no_room(err: BaseException, directory: Path) -> bool:
    """Whether something failed because the disk is full.

    SQLite says so in more than one way, some of which stand for a broken disk as well.
    """
    if isinstance(err, OSError):
        return err.errno in _NO_ROOM
    if isinstance(err, sqlite3.Error):
        if getattr(err, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            return True
        return free_bytes(directory) < _NOTHING
    return False
