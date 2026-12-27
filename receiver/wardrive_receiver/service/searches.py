"""Saved searches: named filter sets the operator keeps for the data views.

Stored in one owner-only JSON file beside the token registry
(``saved_searches.json``), written atomically. A saved search holds a name and
the filters of the observations and map views, nothing more; the filters are
checked by the same rules as a live request, both when one is saved and again
when the file is read back, so a file edited by hand cannot put an unchecked
value in front of the index.

Blocking file I/O: call the methods from a worker thread, never from the event
loop. One lock serialises them, so two saves cannot both pass the count check.
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import NEWER_DATA, AdminError, Unavailable
from .state import StateError, newer_version, read_json, write_json_atomic

_LOGGER = logging.getLogger(__name__)

MAX_SAVED_SEARCHES = 50
MAX_NAME_LENGTH = 64
_ID_LENGTH = 32
FILE_VERSION = 1

Validator = Callable[[dict[str, str]], dict[str, str]]


def clean_name(value: object) -> str:
    """A search's name: printable text, 1 to 64 characters after trimming."""
    if not isinstance(value, str):
        raise AdminError(400, "invalid_name")
    name = value.strip()
    if not 1 <= len(name) <= MAX_NAME_LENGTH or not name.isprintable():
        raise AdminError(400, "invalid_name")
    return name


def valid_id(value: str) -> bool:
    return len(value) == _ID_LENGTH and all(char in "0123456789abcdef" for char in value)


class SavedSearches:
    """The saved searches of one receiver."""

    def __init__(self, path: Path, validate: Validator) -> None:
        self._path = path
        self._validate = validate
        self._lock = threading.Lock()

    # -- reading ---------------------------------------------------------------

    def _load(self, *, to_change: bool = False) -> list[dict[str, Any]]:
        try:
            data = read_json(self._path)
        except StateError as err:
            # Not treated as empty: the next save would overwrite the evidence.
            _LOGGER.error("saved searches not readable: %s", err)
            raise AdminError(500, "searches_unreadable") from None
        if data is None:
            return []
        if to_change and newer_version(data, FILE_VERSION):
            raise Unavailable(NEWER_DATA)
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            _LOGGER.error("saved searches file has no item list")
            raise AdminError(500, "searches_unreadable")
        kept: list[dict[str, Any]] = []
        dropped = 0
        for item in items[:MAX_SAVED_SEARCHES]:
            entry = self._checked(item)
            if entry is None:
                dropped += 1
            else:
                kept.append(entry)
        dropped += max(0, len(items) - MAX_SAVED_SEARCHES)
        if dropped:
            _LOGGER.warning("saved searches skipped as invalid: count=%d", dropped)
        return kept

    def _checked(self, item: object) -> dict[str, Any] | None:
        """One stored entry, checked as if it had just been sent; else None."""
        if not isinstance(item, dict):
            return None
        search_id, filters, updated = item.get("id"), item.get("filters"), item.get("updated_at")
        if not isinstance(search_id, str) or not valid_id(search_id):
            return None
        if not isinstance(filters, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in filters.items()
        ):
            return None
        if not isinstance(updated, str) or len(updated) > 40:
            return None
        try:
            return {
                "id": search_id,
                "name": clean_name(item.get("name")),
                "filters": self._validate(filters),
                "updated_at": updated,
            }
        except AdminError:
            return None

    def list_sync(self) -> list[dict[str, Any]]:
        with self._lock:
            return sorted(self._load(), key=lambda entry: entry["name"].casefold())

    # -- changing --------------------------------------------------------------

    def _write(self, items: list[dict[str, Any]]) -> None:
        try:
            write_json_atomic(self._path, {"version": FILE_VERSION, "items": items})
        except StateError as err:
            _LOGGER.error("saved searches not written: %s", err)
            raise AdminError(500, "searches_not_saved") from None

    def save_sync(
        self, *, name: object, filters: dict[str, str], search_id: str | None = None
    ) -> dict[str, Any]:
        """Create a search, or replace the name and filters of one that exists."""
        clean = clean_name(name)
        checked = self._validate(filters)
        with self._lock:
            items = self._load(to_change=True)
            if any(
                entry["name"].casefold() == clean.casefold() and entry["id"] != search_id
                for entry in items
            ):
                raise AdminError(409, "search_name_taken")
            now = datetime.now(UTC).isoformat(timespec="seconds")
            entry: dict[str, Any]
            if search_id is None:
                if len(items) >= MAX_SAVED_SEARCHES:
                    raise AdminError(409, "search_limit")
                entry = {"id": secrets.token_hex(_ID_LENGTH // 2)}
                items.append(entry)
            else:
                found = next((item for item in items if item["id"] == search_id), None)
                if found is None:
                    raise AdminError(404, "search_not_found")
                entry = found
            entry.update({"name": clean, "filters": checked, "updated_at": now})
            self._write(items)
            return dict(entry)

    def delete_sync(self, *, search_id: str) -> bool:
        with self._lock:
            items = self._load(to_change=True)
            kept = [item for item in items if item["id"] != search_id]
            if len(kept) == len(items):
                return False
            self._write(kept)
            return True
