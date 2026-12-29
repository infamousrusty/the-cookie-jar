"""Support diagnostics: what the service is and how it is doing, not what it holds.

A diagnostics document is made to be attached to a bug report, so it is built
on the assumption that it will be published. It therefore contains settings,
versions, counts and sizes, and nothing read from an upload: no device
address, network name, position or note, and nothing that names a node (no
name, id or token). It carries no path, host name or address of the machine
either; where the listener is bound is reported as a kind (loopback, every
interface, one address), not as the address.

Three properties follow from the review finding this answers (a "diagnostics"
bundle that was a full copy of the database, kept on disk and never purged):

* **Allow-listed.** Every value is named in this module. Nothing is copied
  across from a larger structure, so a field added elsewhere is not included
  until someone adds it here.
* **Never stored.** The document is built in memory for the request that asked
  for it. There is no bundle on disk for retention to forget or a backup to
  pick up.
* **Recorded.** Each one made is written to the audit trail.

It is also built to work when the service is unwell, which is when it is
wanted: each part is gathered on its own, and a part that cannot be read is
reported as unavailable instead of failing the whole document.

Taking a copy of the data itself (an evidence export) is a different operation
with a different purpose. It is not offered here and must never be folded into
this one.
"""

from __future__ import annotations

import ipaddress
import platform
import sqlite3
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any

from ..schema import DB_SCHEMA_VERSION
from .settings import ServiceConfig
from .state import INDEX, LOOKUPS, NODES, SEARCHES, Newer

# Bumped when a field is removed or changes meaning. Adding one does not.
SCHEMA = 1

# Parts that can fail on their own. The names appear in ``unavailable``.
PART_INDEX = "index"
PART_QUARANTINE = "quarantine"
PART_FILES = "files"

_RETENTION_NUMBERS = ("uploads_purged", "bytes_freed", "quarantine_expired")


def bind_scope(host: str) -> str:
    """The kind of address the listener is bound to, never the address."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # A host name. ``localhost`` is the only one whose meaning is fixed.
        return "loopback" if host.strip().lower() == "localhost" else "named_host"
    if address.is_unspecified:
        return "all_interfaces"
    if address.is_loopback:
        return "loopback"
    return "one_address"


def _package_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def versions() -> dict[str, str | None]:
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "aiohttp": _package_version("aiohttp"),
        "sqlite": sqlite3.sqlite_version,
        "index_schema": str(DB_SCHEMA_VERSION),
        "machine": platform.machine() or None,
    }


def configuration(config: ServiceConfig) -> dict[str, dict[str, Any]]:
    """The settings that decide behaviour. No path, address or host name."""
    ingest, storage = config.ingest, config.storage
    return {
        "listener": {
            "bind": bind_scope(ingest.host),
            "port": ingest.port,
            "tls": ingest.tls_cert is not None and ingest.tls_key is not None,
            "require_https": ingest.require_https,
            # How many, not which: a proxy's address describes the network.
            "trusted_proxies": len(ingest.trusted_proxies),
            "max_payload_bytes": ingest.max_payload_bytes,
            "max_concurrent": ingest.max_concurrent,
            "aggregate_per_minute": ingest.aggregate_per_minute,
            "body_timeout_seconds": ingest.body_timeout,
        },
        "storage": {
            "max_archive_bytes": storage.max_archive_bytes,
            "min_free_bytes": storage.min_free_bytes,
            "retention_days": storage.retention_days,
            "remember_devices_days": storage.remember_devices_days,
            "quarantine_days": storage.quarantine_days,
        },
        "events": {
            "first_seen": config.events.first_seen,
            "max_per_upload": config.events.max_per_upload,
            "home_assistant_details": config.events.home_assistant_details,
        },
    }


def nodes(sources: list[dict[str, Any]]) -> dict[str, int]:
    """How many nodes are registered and how many may upload. Not which."""
    return {
        "registered": len(sources),
        "enabled": sum(1 for source in sources if source.get("enabled") is True),
    }


def newer_data(newer: tuple[Newer, ...]) -> dict[str, int]:
    """The version of each part that a newer release wrote; 0 for the others."""
    found = {item.part: item.found for item in newer}
    return {part: found.get(part, 0) for part in (INDEX, NODES, SEARCHES, LOOKUPS)}


def index(stats: dict[str, Any]) -> dict[str, int]:
    """Totals from the index. The per-type breakdowns are left out on purpose.

    Their keys are text taken from uploads (a radio type, a category), and
    nothing an upload supplied belongs in this document.
    """
    return {
        "uploads": int(stats["uploads"]),
        "observations": int(stats["observations"]),
        "integrity_warnings": int(stats["integrity_warnings"]),
    }


def retention(last_run: dict[str, Any] | None) -> dict[str, Any] | None:
    """The last retention run: when, whether it finished, and how much it removed."""
    if last_run is None:
        return None
    summary: dict[str, Any] = {
        "ran_at": str(last_run["ran_at"]),
        "cutoff": str(last_run["cutoff"]),
        "complete": last_run["complete"] is True,
    }
    for field in _RETENTION_NUMBERS:
        summary[field] = int(last_run[field])
    return summary


def file_sizes(database_path: Path) -> dict[str, int]:
    """Sizes of the index file and its write-ahead log. No names, no paths."""

    def size(path: Path) -> int:
        try:
            return path.stat().st_size
        except FileNotFoundError:
            return 0

    return {
        "index_bytes": size(database_path),
        "index_wal_bytes": size(Path(str(database_path) + "-wal")),
    }


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
