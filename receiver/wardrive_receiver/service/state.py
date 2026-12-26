"""Durable, atomic JSON state files, and the rule for files of a newer release.

The files with the nodes, the saved searches and the lookup lists, and the index,
name the version of their format. One with a higher version than this release knows
was written by a newer release: it is read as far as this one understands it, shown,
and never written (:class:`Newer`). Writing it would drop what only the newer release
knows, without a word to anybody.

Two things have to stay as they are in every release for that. The version is a whole
number, under the same key of the file or in ``meta`` of the index. And a change to
the files of the archive, which have no version of their own, raises the index's
``DB_SCHEMA_VERSION``.

Blocking file I/O: call these from a worker thread, never from the event loop.
"""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class StateError(RuntimeError):
    """A state file could not be read or written."""


# What a newer release can have written. The names are part of the status answer.
INDEX = "index"
NODES = "nodes"
SEARCHES = "searches"
LOOKUPS = "lookups"


@dataclass(frozen=True, slots=True)
class Newer:
    """One thing that a newer release wrote, and the version this release knows."""

    part: str
    found: int
    known: int


def newer_version(data: object, known: int, key: str = "version") -> int | None:
    """The version a state file has, if it is higher than ``known``; else ``None``."""
    found = data.get(key) if isinstance(data, dict) else None
    return found if type(found) is int and found > known else None


def fsync_directory(directory: Path) -> None:
    """Flush a directory entry so a rename survives power loss."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json_atomic(path: Path, data: Any) -> None:
    """Replace ``path`` with ``data`` so a reader sees the old or the new file.

    The new content is written to a sibling temporary file created with mode
    0600, flushed to disk, then renamed over the target. A crash at any point
    leaves either the previous file or the complete new one, never a torn one.
    """
    encoded = json.dumps(data, separators=(",", ":"), sort_keys=True).encode("utf-8")
    temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        os.replace(temporary, path)
        fsync_directory(path.parent)
    except OSError as err:
        temporary.unlink(missing_ok=True)
        raise StateError(f"cannot write {path.name}: {err.strerror or err}") from err


def read_json(path: Path) -> Any | None:
    """Return the decoded file, or ``None`` when it does not exist.

    A file that exists but cannot be decoded is an error, not an empty state:
    starting from nothing would discard every credential digest and the next
    write would destroy the evidence of what went wrong.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as err:
        raise StateError(f"cannot read {path.name}: {err.strerror or err}") from err
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise StateError(f"{path.name} is not valid JSON; move it aside to start afresh") from err
