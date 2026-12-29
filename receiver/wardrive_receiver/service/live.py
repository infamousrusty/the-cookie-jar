"""Data that arrives while a device listens: confirmed once it is on the disk, stored in parts.

A device sends its lines (``lines.py``) in numbered batches. A batch is written to a file of
its session and flushed to the disk, and only then confirmed, so what was confirmed is still
there after a power cut. After a lost link the device is told which number comes next, sends
from there, and nothing is stored twice.

Every few minutes the file is closed and goes the way of every upload: into the archive, into
the index, and out again when its time is up. The file is what is archived. It begins with the
device's first line and has a line behind each batch with its number, which is all that a start
after a crash needs to go on (:meth:`Live.recover_sync`).

A radio reports the same device many times a minute. One line of each is kept for a minute,
with how often it was heard, unless its signal gets much better or the sender has moved.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from math import cos, hypot, radians
from pathlib import Path
from typing import Any

from .. import categories, lines
from ..files import fsync_directory

_LOGGER = logging.getLogger(__name__)

MAX_BATCH_LINES = 500
MAX_BATCH_BYTES = 256 * 1024

#: A part is closed when it has so many bytes, or is so old.
PART_BYTES = 2 * 1024 * 1024
PART_SECONDS = 300.0
#: A session from which nothing came for so long is over. Its number is not known after that.
SESSION_SECONDS = 24 * 3600.0
MAX_SESSIONS = 64
MAX_SESSIONS_OF_ONE = 4
#: So many closed parts may wait for the archive before no more is taken.
MAX_WAITING = 16
_TICK_SECONDS = 15.0

THIN_SECONDS = {"aircraft": 15.0, "ship": 30.0, "sensor": 30.0}
THIN_SECONDS_ELSE = 60.0
THIN_DECIBELS = 10
THIN_METRES = 25.0
_MAX_THINNED = 20_000

#: What is shown of what was heard last. In memory only.
MAX_SHOWN = 500
SHOWN_SECONDS = 1800.0
_SHOWN_AS = {"wifi": "ap", "ble": "bt", "zigbee": "zigbee", "find": "find"}
# What each kind of line is about (``categories.py``). A detection says itself what it found.
_GROUPS = {
    "wifi": categories.NETWORKS,
    "ble": categories.PERSONAL,
    "zigbee": categories.HOME,
    "sensor": categories.HOME,
    "aircraft": categories.AIR_AND_SEA,
    "ship": categories.AIR_AND_SEA,
    "station": categories.MESH,
}

_SESSION = re.compile(r"[A-Za-z0-9_-]{16,64}")
_FILE = re.compile(r"([0-9a-f]{16})\.([A-Za-z0-9_-]{16,64})\.(\d{8})\.lines")


class LiveRefused(Exception):
    """A batch that is not taken. ``after``: seconds after which it may be."""

    def __init__(self, code: str, after: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.after = after


@dataclass(frozen=True, slots=True)
class Taken:
    """What became of a batch. ``is_new`` is false for one that was confirmed before."""

    is_new: bool
    kept: int = 0
    thinned: int = 0
    skipped: int = 0


@dataclass(slots=True)
class _Last:
    at: float
    rssi: int | None
    where: tuple[float, float] | None
    unsaid: int = 0


class Thinner:
    """Says which lines tell something that the last one of the same device did not."""

    def __init__(self) -> None:
        self._last: OrderedDict[tuple[Any, ...], _Last] = OrderedDict()

    def keep(self, line: dict[str, Any], now: float) -> dict[str, Any] | None:
        kind = line["t"]
        names = ("mac", "id", "model", "found", "net", "ssid_hex")
        key = (kind, *(line.get(name) for name in names))
        rssi = line.get("rssi")
        where = (line["lat"], line["lon"]) if "lat" in line else None
        heard = line.get("n", 1)
        last = self._last.get(key)
        if last is not None:
            self._last.move_to_end(key)
            if (
                now - last.at < THIN_SECONDS.get(kind, THIN_SECONDS_ELSE)
                and not (rssi is not None and rssi - (last.rssi or -150) >= THIN_DECIBELS)
                and not _has_moved(last.where, where)
            ):
                last.unsaid += heard
                return None
            heard += last.unsaid
        elif len(self._last) >= _MAX_THINNED:
            self._last.popitem(last=False)
        self._last[key] = _Last(now, rssi, where)
        return {**line, "n": min(heard, 1_000_000)} if heard > 1 else line


def _has_moved(was: tuple[float, float] | None, now: tuple[float, float] | None) -> bool:
    if was is None or now is None:
        return now is not None
    north = (now[0] - was[0]) * 111_320.0
    east = (now[1] - was[1]) * 111_320.0 * cos(radians(now[0]))
    return hypot(north, east) >= THIN_METRES


@dataclass(slots=True)
class Session:
    """One device that sends, from its first line until it is done."""

    source_id: str
    name: str
    key: str
    hello: dict[str, Any]
    part: int = 0
    #: The number that comes next; ``None`` while any will do.
    next: int | None = None
    #: Lines with something heard in the open part, and its size.
    lines: int = 0
    size: int = 0
    part_since: float = 0.0
    since: float = field(default_factory=time.monotonic)
    last: float = field(default_factory=time.monotonic)
    is_connected: bool = False
    #: When the device began to count its ``ms``, in milliseconds since 1970.
    started: int | None = None
    kept: int = 0
    thinned: int = 0
    skipped: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    thinner: Thinner = field(default_factory=Thinner)

    @property
    def file(self) -> str:
        return f"{self.source_id}.{self.key}.{self.part:08d}.lines"

    def opening(self) -> bytes:
        """What a part begins with: who it is from, and what was confirmed before it."""
        text = lines.write(self.hello) + "\n"
        if self.next is not None:
            text += lines.write({"t": lines.BATCH, "n": self.next - 1}) + "\n"
        return text.encode("ascii")


class Live:
    """All sessions, and their files in ``folder``.

    ``run`` runs what blocks, and waits while a backup is made. ``store`` puts a closed part
    into the archive under a key by which it is stored once: it returns whether the part can
    go, and is asked again later if not.
    """

    def __init__(
        self,
        folder: Path,
        *,
        run: Callable[..., Awaitable[Any]],
        store: Callable[[str, str, bytes, str], Awaitable[bool]],
    ) -> None:
        self._folder = folder
        self._run = run
        self._store = store
        self._sessions: dict[tuple[str, str], Session] = {}
        #: The parts that wait for the archive, the oldest first, by the name of their file.
        self._closed: list[str] = []
        self._heard: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._connected: dict[str, Callable[[], None]] = {}
        self._is_due = asyncio.Event()
        self._storing = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    # -- start and stop --------------------------------------------------------

    def recover_sync(self) -> None:
        """Find what an earlier run left. What a crash cut off was never confirmed, and goes."""
        self._folder.mkdir(mode=0o700, exist_ok=True)
        for leftover in self._folder.glob(".*.tmp"):
            leftover.unlink(missing_ok=True)
        found: dict[tuple[str, str], Session] = {}
        for path in sorted(self._folder.iterdir()):
            if (match := _FILE.fullmatch(path.name)) is None:
                continue
            source_id, key, part = match[1], match[2], int(match[3])
            session = self._read_again_sync(path, source_id, key, part)
            if session is None:
                path.replace(path.with_suffix(".unreadable"))
                _LOGGER.error("a part of live data cannot be read and is set aside")
                continue
            if session.lines:
                self._closed.append(path.name)
            found[source_id, key] = session
        for session in found.values():
            if session.lines:
                self._next_part_sync(session)
            self._sessions[session.source_id, session.key] = session

    def _read_again_sync(self, path: Path, source_id: str, key: str, part: int) -> Session | None:
        """The session of a file, which is cut behind its last whole batch."""
        good = number = count = whole = 0
        hello = following = None
        with path.open("rb+") as file:
            for raw in file:
                number += len(raw)
                try:
                    line = lines.load(raw.decode("ascii"))
                    if hello is None:
                        hello, good = lines.hello(line), number
                    elif line.get("t") == lines.BATCH and raw.endswith(b"\n"):
                        good, whole, following = number, count, int(line["n"]) + 1
                    else:
                        count += 1
                except (ValueError, KeyError, TypeError):  # cut off by a crash
                    break
            if hello is None:
                return None
            file.truncate(good)
        age = max(0.0, time.time() - path.stat().st_mtime)
        return Session(
            source_id,
            lines.text(hello.get("from_hex")) or "",
            key,
            hello,
            part=part,
            next=following,
            lines=whole,
            size=good,
            last=time.monotonic() - age,
        )

    def expire_sync(self, before: float) -> None:
        """Delete what was set aside before this time."""
        for path in self._folder.glob("*.unreadable"):
            if path.stat().st_mtime < before:
                path.unlink(missing_ok=True)

    def start(self) -> None:
        self._is_due.set()
        self._task = asyncio.create_task(self._work())

    async def stop(self) -> None:
        """The files stay, and the next start goes on with them."""
        for cut in list(self._connected.values()):
            cut()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    # -- a device sends ----------------------------------------------------------

    async def join(self, source_id: str, name: str, first: dict[str, Any]) -> Session:
        """The session that a device's first line names, or a new one."""
        try:
            hello = lines.hello(first)
        except lines.BadLine as err:
            raise LiveRefused(str(err)) from None
        key = str(hello.pop("session", ""))
        if not _SESSION.fullmatch(key):
            raise LiveRefused("invalid_session")
        if (known := self._sessions.get((source_id, key))) is not None:
            known.last = time.monotonic()
            return known
        own = [one for one in self._sessions.values() if one.source_id == source_id]
        if len(own) >= MAX_SESSIONS_OF_ONE:
            await self._end(min(own, key=lambda one: one.last))
        if len(self._sessions) >= MAX_SESSIONS:
            idle = [one for one in self._sessions.values() if not one.is_connected]
            if not idle:
                raise LiveRefused("too_many_sessions", 60)
            await self._end(min(idle, key=lambda one: one.last))
        hello["from_hex"] = name.encode("utf-8", "replace")[:128].hex()
        session = Session(source_id, name, key, hello, started=hello.get("ts"))
        self._sessions[source_id, key] = session
        return session

    async def take(self, session: Session, number: int, batch: Sequence[Any]) -> Taken:
        """Write a batch to the disk. It is confirmed when this returns.

        Finished also when whoever waits for it goes away, or the number that comes next and
        the file would no longer agree.
        """
        return await asyncio.shield(self._take(session, number, batch))

    async def _take(self, session: Session, number: int, batch: Sequence[Any]) -> Taken:
        async with session.lock:
            if self._sessions.get((session.source_id, session.key)) is not session:
                raise LiveRefused("session_is_over")
            session.last = time.monotonic()
            if session.next is not None and number < session.next:
                return Taken(is_new=False)
            if session.next is not None and number > session.next:
                raise LiveRefused("not_the_next_batch")
            if len(self._closed) >= MAX_WAITING:
                raise LiveRefused("archive_quota_exceeded", 600)
            kept, thinned, skipped = self._sift(session, batch)
            text = "".join(lines.write(line) + "\n" for line in kept)
            text += lines.write({"t": lines.BATCH, "n": number}) + "\n"
            try:
                await self._run(self._append_sync, session, text.encode("ascii"))
            except OSError as err:
                # The batch comes again, and must not look like what was just heard.
                session.thinner = Thinner()
                _LOGGER.error("live data not written: error=%s", err.strerror)
                raise LiveRefused("storage_error", 60) from None
            session.next = number + 1
            if kept and not session.lines:
                session.part_since = time.monotonic()
            session.lines += len(kept)
            session.kept += len(kept)
            session.thinned += thinned
            session.skipped += skipped
            for line in kept:
                self._show(session, line)
            if session.size >= PART_BYTES:
                await self._close_part(session)
        return Taken(True, len(kept), thinned, skipped)

    def _sift(
        self, session: Session, batch: Sequence[Any]
    ) -> tuple[list[dict[str, Any]], int, int]:
        """What of a batch is to be kept, each line with its time."""
        kept, thinned, skipped = [], 0, 0
        now = time.time_ns() // 1_000_000
        for one in batch:
            try:
                line = lines.heard(lines.load(one) if isinstance(one, str) else one)
            except (lines.BadLine, AttributeError):
                skipped += 1
                continue
            if line is None:
                continue
            counted = line.pop("ms", None)
            if "ts" not in line:
                if counted is not None and session.started is None:
                    session.started = now - counted
                line["ts"] = now if counted is None else (session.started or 0) + counted
            if not now - SESSION_SECONDS * 7000 <= line["ts"] <= now + 60_000:
                line["ts"] = now  # a clock that was never set, or a counter that began again
            if (line := session.thinner.keep(line, line["ts"] / 1000)) is None:
                thinned += 1
            else:
                kept.append(line)
        return kept, thinned, skipped

    def _append_sync(self, session: Session, data: bytes) -> None:
        path = self._folder / session.file
        if not session.size:
            self._begin_file_sync(session)
        with path.open("rb+") as file:
            # Not simply behind the end: a write that failed can have left a piece of itself.
            file.seek(session.size)
            file.truncate()
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        session.size += len(data)

    def _begin_file_sync(self, session: Session) -> None:
        path = self._folder / session.file
        opening = session.opening()
        temporary = path.with_name(f".{path.name}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as file:
            file.write(opening)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
        fsync_directory(self._folder)
        session.size = len(opening)

    # -- parts -------------------------------------------------------------------

    def _next_part_sync(self, session: Session) -> None:
        """Begin another part. It is there before the old one goes, so the number stays known."""
        session.part += 1
        session.size = session.lines = 0
        self._begin_file_sync(session)

    async def _close_part(self, session: Session) -> None:
        """For whoever holds the session's lock."""
        if not session.lines:
            return
        closed = session.file
        await self._run(self._next_part_sync, session)
        self._closed.append(closed)
        self._is_due.set()

    async def leave(self, session: Session) -> None:
        """The device is done: what it sent can be stored now."""
        async with session.lock:
            await self._close_part(session)

    async def _end(self, session: Session) -> None:
        async with session.lock:
            await self._close_part(session)
            self._sessions.pop((session.source_id, session.key), None)
            await self._run((self._folder / session.file).unlink, True)

    async def _work(self) -> None:
        while True:
            with suppress(TimeoutError):
                await asyncio.wait_for(self._is_due.wait(), _TICK_SECONDS)
            self._is_due.clear()
            try:
                await self.tidy()
            except Exception:
                # Deliberately broad: what waits is on the disk, and this is tried again.
                _LOGGER.exception("live data could not be put into the archive")

    async def tidy(self, *, everything: bool = False) -> None:
        """Close the parts whose time has come, store the closed ones, forget old sessions."""
        now = time.monotonic()
        for session in list(self._sessions.values()):
            if now - session.last > SESSION_SECONDS and not session.is_connected:
                await self._end(session)
            elif session.lines and (everything or now - session.part_since >= PART_SECONDS):
                await self.leave(session)
        async with self._storing:
            while self._closed:
                if not await self._store_part(self._closed[0]):
                    return
                self._closed.pop(0)

    async def _store_part(self, name: str) -> bool:
        path = self._folder / name
        match = _FILE.fullmatch(name)
        try:
            payload = await self._run(path.read_bytes)
        except FileNotFoundError:
            return True
        if match is None:
            return True
        hello = lines.hello(lines.load(payload.split(b"\n", 1)[0].decode("ascii")))
        source_name = lines.text(hello.get("from_hex")) or ""
        try:
            if not await self._store(match[1], source_name, payload, f"live:{match[2]}:{match[3]}"):
                return False
        except ValueError as err:
            await self._run(path.replace, path.with_suffix(".unreadable"))
            _LOGGER.error("a part of live data was not taken and is set aside: %s", err)
            return True
        await self._run(path.unlink, True)
        return True

    # -- connections ---------------------------------------------------------------

    def connect(self, session: Session, cut: Callable[[], None]) -> None:
        """One link for each device: a new one takes the place of what is left of the old."""
        if (old := self._connected.get(session.source_id)) is not None:
            old()
        self._connected[session.source_id] = cut
        session.is_connected = True

    def disconnect(self, session: Session, cut: Callable[[], None]) -> None:
        if self._connected.get(session.source_id) is cut:
            del self._connected[session.source_id]
        session.is_connected = False
        session.last = time.monotonic()

    def cut(self, source_id: str) -> None:
        """End the link of a device that may not send any more."""
        if (cut := self._connected.get(source_id)) is not None:
            cut()

    # -- showing ---------------------------------------------------------------------

    def _show(self, session: Session, line: dict[str, Any]) -> None:
        kind = line["t"]
        one = line.get("mac") or line.get("id") or line.get("name_hex")
        key = (session.source_id, kind, line.get("model"), one)
        now = time.monotonic()
        before = self._heard.pop(key, None)
        rssi = line.get("rssi")
        levels = (rssi, before["best"] if before else None)
        best = [level for level in levels if level is not None]
        name = lines.text(line.get("ssid_hex") or line.get("name_hex"))
        item = {
            "ref": hashlib.sha256(repr(key).encode()).hexdigest()[:16],
            "from": session.name,
            "source_id": session.source_id,
            "kind": _SHOWN_AS.get(kind, kind),
            "what": line.get("found", ""),
            "group": _GROUPS.get(kind) or categories.group_of(line.get("found", "")),
            "id": line.get("mac") or line.get("id") or "",
            "name": name or line.get("model") or "",
            "detail": line.get("auth") or line.get("addr_type") or "",
            "channel": line.get("ch"),
            "rssi": rssi,
            "best": max(best) if best else None,
            "seen": (before["seen"] if before else 0) + line.get("n", 1),
            "first": before["first"] if before else now,
            "last": now,
        }
        if before and not item["name"]:
            item["name"] = before["name"]
        self._heard[key] = item
        while len(self._heard) > MAX_SHOWN:
            self._heard.popitem(last=False)

    def _still_shown(self, now: float) -> Iterator[dict[str, Any]]:
        for item in reversed(self._heard.values()):
            if now - item["last"] < SHOWN_SECONDS:
                shown = dict(item)
                shown["first_age"] = round(now - shown.pop("first"), 1)
                shown["last_age"] = round(now - shown.pop("last"), 1)
                yield shown

    def snapshot(self) -> dict[str, Any]:
        """Who sends, and what was heard last, the newest first. Ages are in seconds."""
        now = time.monotonic()
        return {
            "sessions": [
                {
                    "source_id": one.source_id,
                    "name": one.name,
                    "is_connected": one.is_connected,
                    "since_age": round(now - one.since, 1),
                    "last_age": round(now - one.last, 1),
                    "kept": one.kept,
                    "thinned": one.thinned,
                    "skipped": one.skipped,
                }
                for one in sorted(self._sessions.values(), key=lambda one: -one.last)
            ],
            "items": list(self._still_shown(now)),
            "keep_seconds": round(SHOWN_SECONDS),
            "waiting_parts": len(self._closed),
        }
