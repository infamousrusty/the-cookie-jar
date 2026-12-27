"""Remote lookup lists the operator adds in Settings (review finding S8).

A lookup list is a published JSON document (vendor prefixes, Bluetooth
company identifiers or service UUIDs, or detection rules) that labels the
observations of every upload indexed after it is added. Whoever controls the
document controls those labels, so the rules here are strict:

* **Fixed hosts.** Only GitHub raw content over HTTPS on port 443
  (``lookup_lists.normalise_lookup_url``). No redirect is followed, so the
  allow-list cannot be stepped around by a 30x.
* **Pinned.** The operator gives the SHA-256 of the document when adding it.
  The bytes are digested before they are parsed, and a document that is not
  the pinned one is refused. A list moves to a newer version only when the
  operator gives that version's SHA-256; there is no unpinned path from the
  interface, and no refresh that could take whatever is published now.
* **Bounded.** 4 MiB at most, counted after decompression, 30 s in all.
* **Validated.** Every entry goes through the same normaliser that loads the
  stored copy; a document with no valid entry is refused.
* **Fail closed on the stored copy.** At every start each stored list is
  checked again (``lookup_lists.load_persisted_lists``): one without a pin,
  whose recorded digest is not its pin, or with no valid entry is not
  loaded. The file itself is owner-only state in the receiver's data
  directory, trusted like ``sources.json``; the fetched document is not kept,
  so its digest is not recomputed at start. A file that cannot be read is
  never overwritten: the receiver labels with the packaged lists alone and
  the Settings view says so.

Observations indexed before a change keep their labels; the record of which
lookup data labelled each one (``lookup_sets``) shows the change.

Blocking file I/O: call the ``*_sync`` methods from a worker thread. One lock
serialises them, so two additions cannot both pass the count check.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp

from ..lookup_lists import (
    LOOKUP_KINDS,
    MAX_LOOKUP_BYTES,
    MAX_LOOKUP_LISTS,
    default_lookup_lists,
    load_persisted_lists,
    normalise_lookup_payload,
    normalise_lookup_url,
    public_lookup_list,
    require_pin,
    verify_document,
)
from .errors import NEWER_DATA, AdminError, Unavailable
from .searches import clean_name
from .state import StateError, newer_version, read_json, write_json_atomic

_LOGGER = logging.getLogger(__name__)

FETCH_TIMEOUT_SECONDS = 30
_CONNECT_TIMEOUT_SECONDS = 10
_CHUNK = 64 * 1024
FILE_VERSION = 1
_USER_AGENT = "the-cookie-jar-receiver lookup-list-fetch"

Fetch = Callable[[str], Awaitable[bytes]]

# What a refusal from the normaliser or the URL check means to the operator.
_VALUE_ERRORS = {
    "invalid_lookup_url": (400, "invalid_lookup_url"),
    "invalid_lookup_sha256": (400, "invalid_lookup_sha256"),
    "lookup_pin_required": (400, "lookup_pin_required"),
    "lookup_pin_mismatch": (409, "lookup_pin_mismatch"),
    "invalid_lookup_payload": (422, "invalid_lookup_payload"),
}


def _refusal(err: ValueError) -> AdminError:
    status, code = _VALUE_ERRORS.get(str(err), (400, "invalid_lookup_payload"))
    return AdminError(status, code)


def valid_id(value: str) -> bool:
    return len(value) == 32 and all(char in "0123456789abcdef" for char in value)


async def fetch_document(
    url: str,
    *,
    connector: aiohttp.BaseConnector | None = None,
    ssl: Any = True,
) -> bytes:
    """GET one lookup document: no redirect, 200 only, at most 4 MiB.

    ``connector`` and ``ssl`` exist for the tests, which serve a document
    under the real host name from a local TLS server; the receiver passes
    neither, so certificates are checked against the system trust store.
    """
    timeout = aiohttp.ClientTimeout(
        total=FETCH_TIMEOUT_SECONDS, sock_connect=_CONNECT_TIMEOUT_SECONDS
    )
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    try:
        async with (
            aiohttp.ClientSession(
                timeout=timeout, connector=connector, headers=headers, trust_env=False
            ) as session,
            session.get(url, allow_redirects=False, ssl=ssl) as response,
        ):
            if response.status != 200:
                _LOGGER.warning("lookup list fetch refused: status=%d", response.status)
                raise AdminError(502, "lookup_fetch_failed")
            declared = response.content_length
            if declared is not None and declared > MAX_LOOKUP_BYTES:
                raise AdminError(502, "lookup_too_large")
            body = bytearray()
            # Counted as read, after any decompression: the declared length is
            # advisory, and a small compressed body can expand without limit.
            async for chunk in response.content.iter_chunked(_CHUNK):
                body.extend(chunk)
                if len(body) > MAX_LOOKUP_BYTES:
                    raise AdminError(502, "lookup_too_large")
            return bytes(body)
    except (TimeoutError, aiohttp.ClientError, OSError) as err:
        _LOGGER.warning("lookup list fetch failed: error=%s", type(err).__name__)
        raise AdminError(502, "lookup_fetch_failed") from None


def _parse(kind: str, payload: bytes, expected_sha256: str) -> tuple[str, list[dict[str, Any]]]:
    """Hold the bytes to their pin, then validate them. Pin first, always."""
    try:
        digest = verify_document(payload, expected_sha256)
        try:
            document = json.loads(payload.decode("utf-8"))
        except (ValueError, RecursionError):
            raise ValueError("invalid_lookup_payload") from None
        return digest, normalise_lookup_payload(kind, document)
    except ValueError as err:
        raise _refusal(err) from None


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class LookupLists:
    """The remote lookup lists of one receiver, and how to fetch them."""

    def __init__(self, path: Path, fetch: Fetch | None = None) -> None:
        self._path = path
        self._fetch = fetch
        self._lock = threading.Lock()

    # -- reading ---------------------------------------------------------------

    def _load(self, *, to_change: bool = False) -> list[dict[str, Any]]:
        try:
            data = read_json(self._path)
        except StateError as err:
            _LOGGER.error("lookup lists not readable: %s", err)
            raise AdminError(500, "lookups_unreadable") from None
        if data is None:
            return []
        if to_change and newer_version(data, FILE_VERSION):
            raise Unavailable(NEWER_DATA)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            _LOGGER.error("lookup lists file has no item list")
            raise AdminError(500, "lookups_unreadable")
        loaded = load_persisted_lists(data)
        dropped = len(data["items"]) - len(loaded)
        if dropped:
            # Unpinned, not matching its pin, or not valid: not used, and not
            # named here, because the file is the operator's to inspect.
            _LOGGER.warning("lookup lists not loaded as invalid or unpinned: count=%d", dropped)
        return loaded

    def effective_sync(self) -> list[dict[str, Any]]:
        """The lists to label with. Packaged lists alone if the file is unreadable."""
        with self._lock:
            try:
                return self._load()
            except AdminError:
                _LOGGER.error("labelling with the packaged lookup lists only")
                return []

    def public_sync(self) -> list[dict[str, Any]]:
        """Built-in and remote lists as the interface shows them, no entries."""
        with self._lock:
            remote = self._load()
        return [*default_lookup_lists(), *(public_lookup_list(item) for item in remote)]

    def _save(self, items: list[dict[str, Any]]) -> None:
        stored = [
            {
                key: item[key]
                for key in (
                    "id",
                    "name",
                    "kind",
                    "url",
                    "expected_sha256",
                    "enabled",
                    "entries",
                    "sha256",
                    "refreshed_at",
                )
            }
            for item in items
        ]
        try:
            write_json_atomic(self._path, {"version": FILE_VERSION, "items": stored})
        except StateError as err:
            _LOGGER.error("lookup lists not saved: %s", err)
            raise AdminError(500, "lookups_not_saved") from None

    # -- changes: checked, then fetched, then stored ---------------------------

    @staticmethod
    def check_new(
        name: object, kind: object, url: object, expected_sha256: object
    ) -> dict[str, str]:
        """Every value of a new list, checked before anything is fetched."""
        clean = clean_name(name)
        if not isinstance(kind, str) or kind not in LOOKUP_KINDS:
            raise AdminError(400, "invalid_lookup_kind")
        if not isinstance(url, str) or not isinstance(expected_sha256, str):
            raise AdminError(400, "invalid_lookup_url")
        try:
            normalised = normalise_lookup_url(url)
            pin = require_pin(expected_sha256)
        except ValueError as err:
            raise _refusal(err) from None
        return {"name": clean, "kind": kind, "url": normalised, "expected_sha256": pin}

    def precheck_add_sync(self, new: dict[str, str]) -> None:
        """Refuse a duplicate or a full store before spending a fetch on it."""
        with self._lock:
            self._refuse_duplicate(self._load(to_change=True), new)

    @staticmethod
    def _refuse_duplicate(items: list[dict[str, Any]], new: dict[str, str]) -> None:
        if len(items) >= MAX_LOOKUP_LISTS:
            raise AdminError(409, "lookup_limit")
        folded = new["name"].casefold()
        for item in items:
            if item["name"].casefold() == folded:
                raise AdminError(409, "lookup_name_taken")
            if item["url"] == new["url"] and item["kind"] == new["kind"]:
                raise AdminError(409, "lookup_already_added")

    async def fetch(self, new: dict[str, str]) -> tuple[str, list[dict[str, Any]]]:
        # Looked up at call time, so a test can stand in for the network.
        fetch = self._fetch or fetch_document
        payload = await fetch(new["url"])
        return _parse(new["kind"], payload, new["expected_sha256"])

    def add_sync(
        self, new: dict[str, str], digest: str, entries: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Store a fetched, verified list. Returns the lists now in effect."""
        with self._lock:
            items = self._load(to_change=True)
            # Checked again under the lock: another addition may have landed
            # while this one was fetching.
            self._refuse_duplicate(items, new)
            items.append(
                {
                    **new,
                    "id": secrets.token_hex(16),
                    "enabled": True,
                    "entries": entries,
                    "sha256": digest,
                    "refreshed_at": _now(),
                }
            )
            self._save(items)
            return items

    def precheck_update_sync(self, list_id: str) -> dict[str, Any]:
        """The list to update, before a fetch is spent on it."""
        with self._lock:
            for item in self._load(to_change=True):
                if item["id"] == list_id:
                    return item
        raise AdminError(404, "lookup_not_found")

    @staticmethod
    def check_pin(expected_sha256: object) -> str:
        """The pin of a list's next version: required, like the first one."""
        if not isinstance(expected_sha256, str):
            raise AdminError(400, "invalid_lookup_sha256")
        try:
            return require_pin(expected_sha256)
        except ValueError as err:
            raise _refusal(err) from None

    def replace_sync(
        self, list_id: str, pin: str, digest: str, entries: list[dict[str, Any]]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Move a list to the version just fetched under its new pin."""
        with self._lock:
            items = self._load(to_change=True)
            for item in items:
                if item["id"] == list_id:
                    previous = dict(item)
                    item.update(
                        expected_sha256=pin, entries=entries, sha256=digest, refreshed_at=_now()
                    )
                    self._save(items)
                    return previous, items
        raise AdminError(404, "lookup_not_found")

    def remove_sync(self, list_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with self._lock:
            items = self._load(to_change=True)
            for index, item in enumerate(items):
                if item["id"] == list_id:
                    del items[index]
                    self._save(items)
                    return item, items
        raise AdminError(404, "lookup_not_found")
