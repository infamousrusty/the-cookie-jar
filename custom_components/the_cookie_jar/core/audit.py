"""What is put on record about commands: one format for both halves (docs/audit-log.md).

A record says who asked for what, by which way in, and what came of it. A command
that is sent leaves two with the same ``id``: ``attempt``, written before it goes
out, and ``sent`` or ``failed`` after. One that is refused leaves ``refused``.

Which commands are on record is ``CommandSpec.audited``. Nothing here reads the
file, and lines from before this format stay as they are.
"""

from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .catalogue import ACTIVE, ATTACK, CommandSpec

VERSION = 2

# ``event``: what became of it.
REFUSED = "refused"  # not sent
ATTEMPT = "attempt"  # sent next
SENT = "sent"  # the Biscuit was given it; what it did with it is not known here
FAILED = "failed"  # not sent after all, or not known to have arrived
DONE = "done"  # nothing for the Biscuit: the app or the integration did it itself
TERMS_ACCEPTED = "terms_accepted"

# ``source``: the way in.
INTERFACE = "interface"  # the app's page, for the Biscuit on the app's own Bluetooth
PROXIED = "proxied"  # the app's page, for one that Home Assistant reaches
ACTION = "action"  # an action of the integration; without a user, an automation
BUTTON = "button"
MQTT = "mqtt"

# The error an attack gets when it cannot be put on record. It is not sent then.
AUDIT_UNAVAILABLE = "audit_unavailable"

# How long an attack waits for its attempt to be on disk, and a Stop for that attack
# in the app's queue. A disk that takes longer is taken for one that cannot be written.
WAIT_SECONDS = 2.0

# A scan that takes turns with others is started every few minutes for as long as
# somebody leaves it on. One that ends like the last is counted, and written once an
# hour.
REPEAT_SECONDS = 3600.0
_MOST_REMEMBERED = 256
# What may wait for a disk that is slow or hangs.
_MOST_WAITING = 1000

_USER_ID = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class Caller:
    """Who asked, as far as the way in knows it.

    ``user`` is the id Home Assistant gives a user, never a name; ``None`` when
    there is nobody to name.
    """

    source: str
    user: str | None = None


def user_id(text: object) -> str | None:
    """``text`` when it is an id of Home Assistant, so that nothing else gets on record."""
    return text if isinstance(text, str) and _USER_ID.fullmatch(text) else None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def record(
    event: str,
    command: str,
    kind: str,
    caller: Caller,
    *,
    node: str = "",
    device: str = "",
    frame: str = "",
    detail: str = "",
) -> dict[str, Any]:
    """One record. ``frame`` is the shown one (``CommandPlan.shown``), with no password in it."""
    return {
        "v": VERSION,
        "id": secrets.token_hex(8),
        "ts": _now(),
        "event": event,
        "node": node,
        "device": device,
        "command": command,
        "class": kind,
        "source": caller.source,
        "user": caller.user,
        "frame": frame,
        "detail": detail,
    }


def of_command(event: str, spec: CommandSpec, caller: Caller, **about: str) -> dict[str, Any]:
    """The record of a catalogue command."""
    return record(event, spec.key, spec.kind.value, caller, **about)


def outcome(attempt: dict[str, Any], event: str, detail: str = "") -> dict[str, Any]:
    """What came of an attempt."""
    return {**attempt, "ts": _now(), "event": event, "detail": detail}


def terms_accepted(entry: dict[str, Any], **about: str) -> dict[str, Any]:
    """The acceptance of the terms, which the ledger holds as ``entry``.

    The ledger is the permanent record. This names it in the log that the commands
    are in, so that one log tells the whole story.
    """
    named = ("region", "terms_version", "terms_sha256", "accepted_by", "record_hash")
    return {
        **record(TERMS_ACCEPTED, "", "", Caller(entry["source"]), **about),
        "ts": entry["accepted_at"],
        **{name: entry[name] for name in named},
    }


async def on_record(written: Future[bool]) -> bool:
    """Wait until a record is on disk (``AuditLog.put``); False when it is not, in good time."""
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            return await asyncio.shield(asyncio.wrap_future(written))
    except TimeoutError:
        return False


def _append(path: Path, line: str, *, to_disk: bool) -> None:
    """Add one whole line, or raise ``OSError``. A new file is its owner's only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        size = os.fstat(fd).st_size
        # What a full disk cut short stays a line of its own.
        torn = size > 0 and os.pread(fd, 1, size - 1) != b"\n"
        data = ("\n" * torn + line + "\n").encode()
        if os.write(fd, data) != len(data):
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(path))
        if to_disk:
            os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(slots=True)
class _Run:
    """The last record of an active scan that may be the first of many alike."""

    since: float
    came_to: tuple[str, str] | None = None  # its outcome, None while it has none
    repeats: int = 0  # how many since ended the same way and were not written


class AuditLog:
    """The file, and the same lines in the log of the process.

    :meth:`put` takes a record and never waits, so a slow disk holds nothing up.
    Whoever puts one sees to it that :meth:`drain` runs soon, in a thread that may
    block. Records are written in the order they were put. Both may be called from
    any thread; :meth:`write` is the two together, for where nothing else happens.
    """

    def __init__(
        self, path: str | Path, log: logging.Logger, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._path = Path(path)
        self._log = log
        self._clock = clock
        self._waiting: deque[tuple[dict[str, Any], Future[bool]]] = deque()
        self._writing = threading.Lock()
        # Used by whoever is writing. The active scans that were written lately, by
        # who asked for what; the attempts written that have no outcome yet; and
        # those that were not written because they looked like a repeat.
        self._runs: dict[tuple[object, ...], _Run] = {}
        self._open: dict[str, None] = {}
        self._held: dict[str, dict[str, Any]] = {}

    def put(self, entry: dict[str, Any]) -> Future[bool]:
        """Take a record. The answer says whether it is on disk: an attack waits for it."""
        written: Future[bool] = Future()
        if len(self._waiting) >= _MOST_WAITING:
            self._log.error("audit write failed: %d records are waiting", _MOST_WAITING)
            self._say(entry, json.dumps(entry))
            written.set_result(False)
        else:
            self._waiting.append((entry, written))
        return written

    def drain(self) -> None:
        """Write what waits. Returns at once when another thread is at it: it writes all."""
        while self._waiting and self._writing.acquire(blocking=False):
            try:
                while self._waiting:
                    entry, written = self._waiting.popleft()
                    written.set_result(self._take(entry))
            finally:
                self._writing.release()

    def write(self, entry: dict[str, Any]) -> bool:
        """Put it on record now. False when that failed."""
        written = self.put(entry)
        self.drain()
        return written.result()

    # -- used by the one thread that writes --------------------------------------

    def _take(self, entry: dict[str, Any]) -> bool:
        if entry["class"] != ACTIVE.value:
            return self._put_down(entry)
        same = ("command", "source", "user", "node", "device", "frame")
        asked = tuple(entry[name] for name in same)
        now, run = self._clock(), self._runs.get(asked)
        lately = run is not None and now - run.since < REPEAT_SECONDS
        if entry["event"] == ATTEMPT:
            if lately:
                _keep(self._held, entry["id"], entry)
                return True
            if not self._put_down(entry, run.repeats if run else 0):
                return False
            _keep(self._open, entry["id"], None)
            _keep(self._runs, asked, _Run(now))
            return True
        came_to = (entry["event"], entry["detail"])
        if entry["id"] in self._open:
            del self._open[entry["id"]]
            if run is not None:
                run.came_to = came_to
            return self._put_down(entry)
        attempt = self._held.pop(entry["id"], None)
        if run is not None and lately and run.came_to == came_to:
            run.repeats += 1
            return True
        # Another end than the last one had: in full, with its attempt.
        repeats = run.repeats if run else 0
        if attempt is not None:
            written = self._put_down(attempt, repeats) and self._put_down(entry)
        else:
            written = self._put_down(entry, repeats)
        if written:
            _keep(self._runs, asked, _Run(now, came_to))
        return written

    def _put_down(self, entry: dict[str, Any], repeats: int = 0) -> bool:
        line = json.dumps({**entry, "repeats": repeats} if repeats else entry)
        # Only this one decides whether something is sent.
        to_disk = entry["class"] == ATTACK.value and entry["event"] == ATTEMPT
        try:
            _append(self._path, line, to_disk=to_disk)
        except (OSError, ValueError) as exc:
            self._log.error("audit write failed: %s", exc)
            written = False
        else:
            written = True
        self._say(entry, line)
        return written

    def _say(self, entry: dict[str, Any], line: str) -> None:
        # Also in the log of the process, so that it is with everything else that
        # happened then, and there at all when the file cannot be written.
        level = logging.WARNING if entry["class"] == ATTACK.value else logging.INFO
        self._log.log(level, "AUDIT %s", line)


def _keep[Key, Value](kept: dict[Key, Value], key: Key, value: Value) -> None:
    """Remember it as the newest; the oldest goes when there are too many."""
    kept.pop(key, None)
    kept[key] = value
    while len(kept) > _MOST_REMEMBERED:
        del kept[next(iter(kept))]
