"""What people decide about findings, in a file beside the archive.

A finding can be worked out again, and gets the same key. What somebody said of it cannot,
so it is written here first and into the index after that, and a new index gets it from here.

The file holds what a finding is about only for as long as that is needed: with the last
upload that a finding rests on the finding goes, and with it what was decided, except that
something is trusted or was no real find. That has to hold for the next time.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Collection, Iterable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from ..files import replace_file
from .store import STATUSES

_LOGGER = logging.getLogger(__name__)

FILE = "finding_decisions.json"
VERSION = 1
MAX_DECISIONS = 5000
MAX_NOTES = 100
MAX_NOTE_LENGTH = 2000
#: These hold without the finding, for when the same is found again.
LASTING = frozenset({"false_positive", "trusted"})
#: Uploads that an escalated finding rests on are not deleted by age: as many as this.
MAX_HELD = 200


class TooMany(Exception):
    """There is no room for one more decision, or for one more note."""


class Unreadable(Exception):
    """There is a file, and it is not what this release writes."""


@dataclass(frozen=True, slots=True)
class Note:
    at: str
    actor: str
    text: str


@dataclass(frozen=True, slots=True)
class Decision:
    status: str = "new"
    at: str = ""
    actor: str = ""
    notes: tuple[Note, ...] = ()
    #: The uploads that have to stay, while somebody works on it.
    uploads: tuple[str, ...] = field(default=())

    def status_for(self, received_at: str) -> str:
        """Its status, given when the last upload came that speaks for it.

        What was dismissed is new again if it goes on after that.
        """
        return "new" if self.status == "dismissed" and received_at > self.at else self.status


def _read(raw: Any) -> dict[str, Decision]:
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        raise ValueError("another version")
    found = {}
    for key, item in raw["items"].items():
        decision = Decision(
            status=item["status"],
            at=item["at"],
            actor=item["actor"],
            notes=tuple(Note(**note) for note in item["notes"]),
            uploads=tuple(item["uploads"]),
        )
        texts = (decision.at, decision.actor, *decision.uploads)
        noted = (text for note in decision.notes for text in (note.at, note.actor, note.text))
        if decision.status not in STATUSES or not all(
            isinstance(text, str) for text in (*texts, *noted)
        ):
            raise ValueError("an entry is not one of this release")
        found[str(key)] = decision
    return found


class Decisions:
    """The file, and what it says. Blocking: for a worker thread."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._items: dict[str, Decision] = {}
        self.is_readable = True

    def load_sync(self) -> None:
        with self._lock:
            try:
                self._items = _read(json.loads(self._path.read_text(encoding="utf-8")))
                self.is_readable = True
            except FileNotFoundError:
                self._items, self.is_readable = {}, True
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                # It is left as it is. Nothing is decided until somebody has seen to it.
                self._items, self.is_readable = {}, False
                _LOGGER.error("%s cannot be read, and is left as it is", self._path.name)

    def of(self, key: str) -> Decision:
        return self._items.get(key, Decision())

    def held(self) -> frozenset[str]:
        """The uploads that stay, because somebody works on what they say."""
        return frozenset(upload for one in self._items.values() for upload in one.uploads)

    def decide_sync(
        self,
        key: str,
        *,
        at: str,
        actor: str,
        status: str | None = None,
        note: str = "",
        uploads: Iterable[str] = (),
    ) -> Decision:
        """Write down a decision, a note or both. ``uploads`` is what the finding rests on."""
        with self._lock:
            before = self._items.get(key)
            if before is None and len(self._items) >= MAX_DECISIONS:
                raise TooMany("decisions")
            now = before or Decision()
            if status is not None:
                held = tuple(uploads)[:MAX_HELD] if status == "escalated" else ()
                now = replace(now, status=status, at=at, actor=actor, uploads=held)
            if note:
                if len(now.notes) >= MAX_NOTES:
                    raise TooMany("notes")
                now = replace(now, notes=(*now.notes, Note(at, actor, note[:MAX_NOTE_LENGTH])))
            self._write({**self._items, key: now})
            return now

    def hold_sync(self, key: str, upload_id: str) -> None:
        """One more upload speaks for something that somebody works on."""
        with self._lock:
            one = self._items.get(key)
            if one is None or one.status != "escalated" or upload_id in one.uploads:
                return
            if len(one.uploads) < MAX_HELD:
                self._write({**self._items, key: replace(one, uploads=(*one.uploads, upload_id))})

    def tidy_sync(self, there: Collection[str]) -> int:
        """Forget what was decided about findings that are gone. ``there`` has all others."""
        with self._lock:
            left = {
                key: replace(one, notes=()) if key not in there and one.notes else one
                for key, one in self._items.items()
                if key in there or one.status in LASTING
            }
            gone = len(self._items) - len(left)
            if left != self._items:
                self._write(left)
            return gone

    def _write(self, items: dict[str, Decision]) -> None:
        if not self.is_readable:
            raise Unreadable(self._path.name)
        body = {"version": VERSION, "items": {key: asdict(one) for key, one in items.items()}}
        replace_file(self._path, json.dumps(body, ensure_ascii=True).encode())
        self._items = items


def put_into_index(db: sqlite3.Connection, decisions: Decisions, keys: Iterable[str]) -> None:
    """Give findings the status that was decided for them."""
    for key in keys:
        row = db.execute("SELECT received_at,status FROM findings WHERE key=?", (key,)).fetchone()
        if row is not None and row["status"] != (
            status := decisions.of(key).status_for(row["received_at"])
        ):
            db.execute("UPDATE findings SET status=? WHERE key=?", (status, key))
