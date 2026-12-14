"""The receiver: credentials, quotas, the archive and the index behind one object.

Everything that touches the disk or the database runs on a private worker pool.
The event loop only ever awaits. Two locks order the work:

* ``_state_lock`` serialises every change to the credential and quota state, so
  the file on disk always matches a state the registry actually passed through.
* ``_accept_lock`` serialises accepted uploads, which makes "check the upload
  id, archive, index" atomic with respect to a concurrent replay.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import stat
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from ..database import WardriveDatabase
from ..parser import DEFAULT_LIMITS, ParserLimits, PayloadError, parse_upload
from ..security import (
    DEFAULT_SOURCE_QUOTA_PER_HOUR,
    SourceTokenRegistry,
    generate_token,
)
from .archive import ArchiveStore
from .settings import ServiceConfig
from .state import StateError, read_json, write_json_atomic

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")

# Parser failures that mean "this is not a media type the receiver takes".
_UNSUPPORTED_MEDIA = {
    "unsupported_content_type",
    "multipart_not_supported_by_single_payload_parser",
}
_ERROR_CODE = re.compile(r"[a-z0-9_]{1,80}")


class IngestRejected(Exception):
    """An upload was refused. ``code`` is a fixed identifier, safe to return."""

    def __init__(self, status: int, code: str, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.retry_after = retry_after


class AdminError(Exception):
    """An administration request was refused."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


@dataclass(frozen=True, slots=True)
class Source:
    """An authenticated node, as the ingest path sees it. Holds no credential."""

    source_id: str
    name: str
    quota_per_hour: int


@dataclass(frozen=True, slots=True)
class AcceptResult:
    status: str  # "accepted" or "duplicate"
    upload_id: str
    records: int
    payload_format: str
    sha256: str


def idempotent_upload_id(source_id: str, idempotency_key: str) -> str:
    """Derive the upload id from the node and its Idempotency-Key.

    Making the key *be* the upload's primary key puts replay detection in the
    same database transaction as the index. There is no separate idempotency
    table to fall out of step after a crash, and no cap on how many keys are
    remembered: a key is remembered exactly as long as its upload is retained.
    The node's server-assigned id is part of the hash, so one node cannot
    collide with, or probe for, another node's uploads.
    """
    message = b"\x00".join(
        (b"wardrive-upload-v1", source_id.encode("utf-8"), idempotency_key.encode("utf-8"))
    )
    return hashlib.sha256(message).hexdigest()[:32]


def _safe_code(error: Exception) -> str:
    """Return a parser error code only when it is a plain identifier.

    A few parser codes embed text taken from the payload (a frame name). That
    is never echoed to the client or written to the log.
    """
    code = str(error)
    return code if _ERROR_CODE.fullmatch(code) else "invalid_payload"


class Receiver:
    def __init__(self, config: ServiceConfig, *, limits: ParserLimits = DEFAULT_LIMITS) -> None:
        self.config = config
        self._limits = limits
        self._data_dir = config.storage.data_dir
        self._sources_path = self._data_dir / "sources.json"
        self._archive = ArchiveStore(self._data_dir / "archive")
        self._registry = SourceTokenRegistry()
        self._db: WardriveDatabase | None = None
        self._archive_bytes = 0
        self._executor: ThreadPoolExecutor | None = None
        self._state_lock = asyncio.Lock()
        self._accept_lock = asyncio.Lock()
        self._accepted = 0
        self._duplicates = 0
        self._started_at = time.time()

    # -- lifecycle ---------------------------------------------------------

    async def _run(self, function: Callable[..., _T], *args: Any) -> _T:
        if self._executor is None:
            raise RuntimeError("receiver is not started")
        return await asyncio.get_running_loop().run_in_executor(self._executor, function, *args)

    async def start(self) -> None:
        """Open the state, the archive and the index; recover unindexed uploads."""
        # Two workers: one upload being parsed and indexed must not hold up the
        # small state writes behind every authenticated request.
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="receiver")
        try:
            recovery = await self._run(self._start_sync)
        except BaseException:
            await self.stop()
            raise
        _LOGGER.info(
            "receiver ready: sources=%d archive_bytes=%d recovered=%d unreadable=%d "
            "archive_missing=%d",
            len(self._registry.sources),
            self._archive_bytes,
            recovery["indexed"],
            recovery["failed"],
            recovery["missing"],
        )

    def _start_sync(self) -> dict[str, int]:
        previous_umask = os.umask(0o077)
        try:
            self._data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Owner only, even where the directory already existed more open.
            os.chmod(self._data_dir, stat.S_IRWXU)
            saved = read_json(self._sources_path)
            if saved is not None and not isinstance(saved, dict):
                raise StateError("sources.json is not an object; move it aside to start afresh")
            self._registry = SourceTokenRegistry(saved)
            self._archive.prepare_sync()
            # Constructed here, on a worker thread: the constructor loads the
            # offline registries from disk and refuses to run on an event loop.
            database = WardriveDatabase(self._data_dir / "wardrive.sqlite3")
            database.initialize_sync()
            # An upload archived just before a crash was never indexed. Index it
            # now, before the listener can be asked to replay it.
            recovery: dict[str, int] = database.restore_archive_sync(self._archive.root)
            self._db = database
            self._archive_bytes = self._archive.size_bytes_sync()
            return recovery
        finally:
            os.umask(previous_umask)

    async def stop(self) -> None:
        executor, self._executor = self._executor, None
        if executor is not None:
            await asyncio.get_running_loop().run_in_executor(None, executor.shutdown, True)

    @property
    def database(self) -> WardriveDatabase:
        if self._db is None:
            raise RuntimeError("receiver is not started")
        return self._db

    # -- authentication and quota -------------------------------------------

    def authenticate(self, token: str) -> Source | None:
        """Match a bearer token against the stored digests, in constant time."""
        match = self._registry.authenticate(token)
        if match is None:
            return None
        return Source(match["source_id"], match["name"], int(match["quota_per_hour"]))

    def quota_retry_after(self, source: Source) -> int | None:
        """Seconds until the node's hourly budget has room, without spending any."""
        return self._registry.quota_retry_after(source.source_id)

    async def consume_quota(self, source: Source) -> int | None:
        """Spend one upload from the node's hourly budget and persist the window.

        Fails closed: if the window cannot be written to disk the caller gets a
        ``StateError`` and must refuse the upload, because a budget that resets
        on restart is not a budget.
        """
        async with self._state_lock:
            retry_after = self._registry.consume_quota(source.source_id)
            if retry_after is not None:
                return retry_after
            await self._run(write_json_atomic, self._sources_path, self._registry.as_store_data())
            return None

    # -- accepting an upload ------------------------------------------------

    async def accept(
        self,
        *,
        token: str,
        source: Source,
        payload: bytes,
        content_type: str | None,
        idempotency_key: str | None,
    ) -> AcceptResult:
        """Parse, archive and index one upload. Raises ``IngestRejected``."""
        async with self._accept_lock:
            # The body may have taken minutes to arrive. A credential revoked or
            # rotated in the meantime must not get its upload stored.
            current = self.authenticate(token)
            if current is None or current.source_id != source.source_id:
                raise IngestRejected(401, "unauthorized")
            result = await self._run(
                self._accept_sync, current, payload, content_type, idempotency_key
            )
        if result.status == "accepted":
            self._accepted += 1
            _LOGGER.info(
                "upload accepted: upload_id=%s source_id=%s format=%s records=%d bytes=%d",
                result.upload_id,
                source.source_id,
                result.payload_format,
                result.records,
                len(payload),
            )
        else:
            self._duplicates += 1
            _LOGGER.info(
                "upload replayed: upload_id=%s source_id=%s", result.upload_id, source.source_id
            )
        return result

    def _accept_sync(
        self, source: Source, payload: bytes, content_type: str | None, idempotency_key: str | None
    ) -> AcceptResult:
        database = self.database
        sha256 = hashlib.sha256(payload).hexdigest()
        if idempotency_key is None:
            upload_id = secrets.token_hex(16)
        else:
            upload_id = idempotent_upload_id(source.source_id, idempotency_key)
            existing = database.get_upload_sync(upload_id)
            if existing is not None:
                if str(existing["sha256"]) != sha256:
                    raise IngestRejected(409, "idempotency_key_reused")
                return AcceptResult(
                    "duplicate",
                    upload_id,
                    int(existing["record_count"]),
                    str(existing["format"]),
                    sha256,
                )

        # The one and only parse of this payload (review finding S1).
        try:
            parsed = parse_upload(payload, content_type, self._limits)
        except PayloadError as err:
            code = _safe_code(err)
            raise IngestRejected(415 if code in _UNSUPPORTED_MEDIA else 400, code) from None

        if self._archive_bytes + len(payload) > self.config.storage.max_archive_bytes:
            raise IngestRejected(507, "archive_quota_exceeded")

        received_at = datetime.now(UTC)
        metadata: dict[str, Any] = {
            "submission_id": upload_id,
            "received_at": received_at.isoformat(),
            "format": parsed.format,
            "content_type": (content_type or "")[:200],
            "payload_sha256": sha256,
            "payload_bytes": len(payload),
            "source_id": source.source_id,
            "source_name": source.name,
            "source_metadata": parsed.source_metadata,
        }
        # Archive first: once the raw upload is on disk a failed or interrupted
        # index can be redone from it.
        try:
            relative, written = self._archive.write_sync(
                upload_id, received_at, parsed.format, payload, metadata
            )
        except OSError as err:
            _LOGGER.error("archive write failed: upload_id=%s error=%s", upload_id, err.strerror)
            raise IngestRejected(500, "storage_error") from None
        try:
            indexed = database.ingest_upload_sync(
                payload, metadata, relative, records=parsed.records
            )
        except Exception as err:
            # Deliberately broad. Whatever went wrong, nothing was acknowledged,
            # so nothing may stay: a 5xx must mean "not stored", or a retry
            # would store the upload twice and recovery would re-index an
            # archive the sender was told had failed.
            self._archive.remove_sync(relative)
            _LOGGER.error(
                "index failed, upload discarded: upload_id=%s error=%s",
                upload_id,
                type(err).__name__,
            )
            raise IngestRejected(500, "storage_error") from None
        self._archive_bytes += written
        return AcceptResult(
            "accepted",
            upload_id,
            indexed if isinstance(indexed, int) else indexed[0],
            parsed.format,
            sha256,
        )

    # -- administration ------------------------------------------------------

    def list_sources(self) -> list[dict[str, Any]]:
        return self._registry.list_sources()

    async def _mutate(
        self,
        change: Callable[[SourceTokenRegistry], _T],
        *,
        action: str,
        source_id: str | None,
        details: dict[str, Any],
    ) -> _T:
        """Apply one credential change, durably, or not at all.

        The change is made on a copy. Only once the copy is on disk does it
        replace the live registry, so a failed write can never leave the
        process honouring a credential the file does not record, or the
        reverse.
        """
        async with self._state_lock:
            candidate = SourceTokenRegistry(self._registry.as_store_data())
            try:
                outcome = change(candidate)
            except ValueError as err:
                code = str(err)
                raise AdminError(404 if code == "source_not_found" else 409, code) from None
            await self._run(write_json_atomic, self._sources_path, candidate.as_store_data())
            self._registry = candidate
        target = source_id if source_id is not None else str(outcome)
        _LOGGER.info("node registry changed: action=%s source_id=%s", action, target)
        # The change is already durable. Failing the request because the audit
        # row could not be written would hide a token that now works, so the
        # gap is logged instead.
        try:
            await self._run(self.database.audit_action_sync, action, "source", target, details)
        except sqlite3.Error as err:
            _LOGGER.error(
                "audit row not written: action=%s source_id=%s error=%s",
                action,
                target,
                type(err).__name__,
            )
        return outcome

    async def add_source(
        self, name: str, quota_per_hour: int = DEFAULT_SOURCE_QUOTA_PER_HOUR
    ) -> tuple[str, str]:
        """Register a node. Returns its id and its token, which is not kept."""
        token = generate_token()
        source_id = await self._mutate(
            lambda registry: registry.add_source(name, token, quota_per_hour),
            action="source_added",
            source_id=None,
            details={"quota_per_hour": int(quota_per_hour)},
        )
        return source_id, token

    async def rotate_source(self, source_id: str) -> str:
        """Replace a node's token. The old one stops working immediately."""
        token = generate_token()
        await self._mutate(
            lambda registry: registry.rotate_source(source_id, token),
            action="source_rotated",
            source_id=source_id,
            details={},
        )
        return token

    async def update_source(
        self, source_id: str, *, quota_per_hour: int | None = None, enabled: bool | None = None
    ) -> None:
        def change(registry: SourceTokenRegistry) -> None:
            if quota_per_hour is not None:
                registry.set_source_quota(source_id, quota_per_hour)
            if enabled is not None:
                registry.set_source_enabled(source_id, enabled)
            if source_id not in registry.sources:
                raise ValueError("source_not_found")

        details: dict[str, Any] = {}
        if quota_per_hour is not None:
            details["quota_per_hour"] = int(quota_per_hour)
        if enabled is not None:
            details["enabled"] = bool(enabled)
        await self._mutate(change, action="source_updated", source_id=source_id, details=details)

    async def remove_source(self, source_id: str) -> None:
        """Revoke a node. An empty registry is valid: every upload is refused."""
        await self._mutate(
            lambda registry: registry.remove_source(source_id, allow_last=True),
            action="source_revoked",
            source_id=source_id,
            details={},
        )

    async def status(self) -> dict[str, Any]:
        stats = await self._run(self.database.stats_sync, self._archive_bytes)
        return {
            "uptime_seconds": int(time.time() - self._started_at),
            "sources": len(self._registry.sources),
            "accepted_since_start": self._accepted,
            "replayed_since_start": self._duplicates,
            "archive_bytes": self._archive_bytes,
            "max_archive_bytes": self.config.storage.max_archive_bytes,
            "uploads": stats["uploads"],
            "observations": stats["observations"],
            "integrity_warnings": stats["integrity_warnings"],
        }
