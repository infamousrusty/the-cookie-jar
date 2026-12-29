"""The receiver's support diagnostics, as far as the admin UI will pass them on.

The receiver builds its diagnostics from an allow-list of its own (settings,
versions, counts and sizes: nothing from an upload, nothing that names a node,
no path or address). This module is the second, independent allow-list in
front of the browser: the document is rebuilt here value by value, each one
checked for its type and, where it is text, for its exact form. A receiver
that one day put something else into its answer would have it dropped here
rather than downloaded and attached to a public bug report.

Free text is the risk in a document like this, so no value is free text: a
string is a version number, a UTC timestamp or one of a fixed set of words.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from .receiver_errors import (
    ARCHIVE_QUOTA_EXCEEDED,
    DATA_FROM_NEWER_RELEASE,
    INDEX_BEING_REBUILT,
    INDEX_DAMAGED,
    NOT_ENOUGH_DISK_SPACE,
)

# What the document's parts may be called when one could not be read.
PARTS = ("index", "quarantine", "files")

_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9.+_-]{0,39}")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00")
_BIND_SCOPES = frozenset({"loopback", "all_interfaces", "one_address", "named_host"})
# Whether the receiver refuses uploads now, and why (``service/errors.py`` there).
REFUSALS = frozenset(
    {
        "no",
        "backup_running",
        ARCHIVE_QUOTA_EXCEEDED,
        DATA_FROM_NEWER_RELEASE,
        INDEX_BEING_REBUILT,
        INDEX_DAMAGED,
        NOT_ENOUGH_DISK_SPACE,
    }
)

Check = Callable[[object], object | None]


def _count(value: object) -> int | None:
    """A whole number that is not negative (and not ``True``)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _seconds(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _matching(pattern: re.Pattern[str]) -> Check:
    def check(value: object) -> str | None:
        return value if isinstance(value, str) and pattern.fullmatch(value) else None

    return check


def _bind(value: object) -> str | None:
    return value if isinstance(value, str) and value in _BIND_SCOPES else None


def _refusal(value: object) -> str | None:
    return value if isinstance(value, str) and value in REFUSALS else None


_version = _matching(_VERSION)
_timestamp = _matching(_TIMESTAMP)

# Section -> field -> check. A section or field not listed here does not exist
# as far as the browser is concerned.
_SECTIONS: dict[str, dict[str, Check]] = {
    "versions": {
        "python": _version,
        "implementation": _version,
        "aiohttp": _version,
        "sqlite": _version,
        "index_schema": _version,
        "machine": _version,
    },
    "listener": {
        "bind": _bind,
        "port": _count,
        "tls": _flag,
        "require_https": _flag,
        "trusted_proxies": _count,
        "max_payload_bytes": _count,
        "max_concurrent": _count,
        "aggregate_per_minute": _count,
        "body_timeout_seconds": _seconds,
    },
    "storage": {
        "max_archive_bytes": _count,
        "min_free_bytes": _count,
        "retention_days": _count,
        "remember_devices_days": _count,
        "quarantine_days": _count,
    },
    "events": {
        "first_seen": _flag,
        "max_per_upload": _count,
        "home_assistant_details": _flag,
    },
    "process": {
        "uptime_seconds": _count,
        "accepted_since_start": _count,
        "replayed_since_start": _count,
        "archive_bytes": _count,
        "free_bytes": _count,
        "refusing_uploads": _refusal,
    },
    "nodes": {"registered": _count, "enabled": _count},
    "newer_data": {"index": _count, "nodes": _count, "searches": _count, "lookups": _count},
    "retention": {
        "ran_at": _timestamp,
        "cutoff": _timestamp,
        "complete": _flag,
        "uploads_purged": _count,
        "bytes_freed": _count,
        "quarantine_expired": _count,
    },
    "index": {"uploads": _count, "observations": _count, "integrity_warnings": _count},
    "quarantine": {"entries": _count, "bytes": _count},
    "files": {"index_bytes": _count, "index_wal_bytes": _count},
}

SECTIONS = tuple(_SECTIONS)


def _section(raw: object, fields: dict[str, Check]) -> dict[str, object] | None:
    """One section, rebuilt from its known fields. ``None`` if it is not there.

    A known field whose value is not of the expected kind is given as ``null``
    rather than left out, so the reader of the document can see that something
    was there and was not passed on.
    """
    if not isinstance(raw, dict):
        return None
    return {name: check(raw.get(name)) for name, check in fields.items()}


def project(raw: dict[str, Any]) -> dict[str, Any]:
    """The diagnostics document, reduced to what is known to be safe to share."""
    document: dict[str, Any] = {
        "schema": _count(raw.get("schema")),
        "generated_at": _timestamp(raw.get("generated_at")),
    }
    for name, fields in _SECTIONS.items():
        document[name] = _section(raw.get(name), fields)
    unavailable = raw.get("unavailable")
    document["unavailable"] = (
        [part for part in PARTS if part in unavailable] if isinstance(unavailable, list) else []
    )
    document["audited"] = raw.get("audited") is True
    return document
