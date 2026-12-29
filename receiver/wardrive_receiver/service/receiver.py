"""The receiver: credentials, quotas, the archive and the index behind one object.

Everything that touches the disk or the database runs on a private worker pool.
The event loop only ever awaits. There are three pools, so that a question about the
index never waits for an upload that is being stored, nor an upload for somebody who
reads: one for what changes something and all else that an upload needs, one for what
only reads, and one for looking over the whole index. Two locks order the work:

* ``_state_lock`` serialises every change to the credential and quota state, so
  the file on disk always matches a state the registry actually passed through.
* ``_accept_lock`` serialises accepted uploads, which makes "check the upload
  id, archive, index" atomic with respect to a concurrent replay. Retention
  takes the same lock for each batch it deletes, so a replayed upload sees its
  original either wholly present or wholly gone.
"""

from __future__ import annotations

import asyncio
import errno
import functools
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import parse_qsl, urlencode

from .. import lines
from ..database import (
    InIndex,
    NewerIndexError,
    ObservationChanged,
    WardriveDatabase,
    is_damage,
    version_of,
)
from ..detection.decisions import FILE as DECISIONS
from ..detection.decisions import Decisions, TooMany, Unreadable
from ..detection.model import Grade
from ..detection.store import catalogue
from ..exchange import EVIDENCE, SHARE_SAFE, evidence, share_safe
from ..exports import FORMATS, Stamp, write_export
from ..lookup_lists import public_lookup_list
from ..parser import DEFAULT_LIMITS, SKIPPED_LINES, ParserLimits, PayloadError, parse_upload
from ..schema import DB_SCHEMA_VERSION
from ..security import (
    DEFAULT_SOURCE_QUOTA_PER_HOUR,
    STORE_VERSION,
    SourceTokenRegistry,
    generate_token,
)
from . import diagnostics, home, lookups, room, searches
from .archive import ArchiveStore
from .certificate import describe
from .detector import Detector
from .errors import (
    ARCHIVE_QUOTA_EXCEEDED,
    BACKUP_RUNNING,
    INDEX_BEING_REBUILT,
    INDEX_DAMAGED,
    NEWER_DATA,
    NOT_ENOUGH_DISK_SPACE,
    AdminError,
    Refusal,
    Unavailable,
)
from .first_seen import KEY_FILE as FIRST_SEEN_KEY
from .first_seen import FirstSeenEvents
from .hold import Hold
from .home import FindingEvents
from .live import MAX_BATCH_BYTES, Live, LiveRefused, Session, Taken
from .lookups import Fetch, LookupLists
from .rebuild import Rebuild, discard_sync, settle_sync
from .settings import ServiceConfig
from .shown import About
from .state import (
    INDEX,
    LOOKUPS,
    NODES,
    SEARCHES,
    Newer,
    StateError,
    load_or_create_key,
    newer_version,
    read_json,
    write_json_atomic,
)

_LOGGER = logging.getLogger(__name__)
_T = TypeVar("_T")

# Parser failures that mean "this is not a media type the receiver takes".
_UNSUPPORTED_MEDIA = {
    "unsupported_content_type",
    "multipart_not_supported_by_single_payload_parser",
}
_ERROR_CODE = re.compile(r"[a-z0-9_]{1,80}")

# What is deleted goes in steps of this many seconds, and one block of observations
# more, with the lock given back in between: a long deletion delays an upload by one
# step at most. The cap bounds a single run of retention at about half an hour; a
# backlog larger than that is finished by the next run.
DELETE_SECONDS = 0.15
PURGE_BATCH = 10
PURGE_MAX_BATCHES = 10_000
# The files of the archive are compared with their digests in steps as well, and
# the disk and the workers are left to others for as long in between.
CHECK_SECONDS = 0.5

# Seconds that a deletion waits, before it answers, until nobody reads what it has
# deleted. The bridge waits longer than that for the answer.
ERASE_WAIT = 5.0
# After that it is tried again, at most this many seconds apart, until it is done.
ERASE_PAUSE = 30.0

# Seconds that a backup waits for the upload that is being stored.
BACKUP_WAIT = 60.0
# Seconds until an index that could not be opened, because the disk was full, is tried again.
ROOM_PAUSE = 60.0
# An index is made anew in steps of so many seconds, so that a backup can come between.
REBUILD_SECONDS = 2.0


class IngestRejected(Exception):
    """An upload was refused. ``code`` is a fixed identifier, safe to return."""

    def __init__(self, status: int, code: str, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.retry_after = retry_after

    @classmethod
    def because(cls, refusal: Refusal) -> IngestRejected:
        return cls(refusal.status, refusal.code, refusal.retry_after)


@dataclass(frozen=True, slots=True)
class Source:
    """An authenticated node, as the ingest path sees it. Holds no credential."""

    source_id: str
    name: str
    quota_per_hour: int


#: Where a file comes from that somebody chose on the app's own page. No node can have this
#: id, because theirs are drawn at random, and nothing can sign in as it.
BY_HAND = Source("0" * 16, "Added in the app", 0)


@dataclass(frozen=True, slots=True)
class AcceptResult:
    status: str  # "accepted" or "duplicate"
    upload_id: str
    records: int
    payload_format: str
    sha256: str
    skipped: int  # lines of a recording without an observation


@dataclass(frozen=True, slots=True)
class OriginalPayload:
    """Where an archived upload's exact bytes are, and what the index says of them."""

    path: Path
    size: int
    payload_format: str
    sha256: str


@dataclass(frozen=True)
class ExportDocument:
    """One export, serialised, and what it holds."""

    body: bytes
    format: str
    rows: int
    total: int
    sha256: str


# The most rows one export holds. The total that matched is reported, so the
# operator can narrow the filters to take the rest.
MAX_EXPORT_ROWS = 10_000
# Detection rules shown in Settings; a remote rule list can hold thousands.
MAX_SIGNATURES_SHOWN = 500
# The key that names, in the audit trail, what an export was searched for.
AUDIT_KEY = "audit_key.json"
# Entries of the audit trail are kept for so long.
AUDIT_DAYS = 365
# The part of the archive's limit above which the oldest live data goes, and how many of
# its parts at once.
LIVE_SHARE = 0.9
MAX_ROOM_STEPS = 50
# What the audit log calls that.
MADE_ROOM = "live_made_room"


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


def _digest_of(text: str, key: bytes) -> str:
    message = b"wardrive-audit-search-v1\x00" + text.strip().lower().encode("utf-8", "replace")
    return hmac.new(key, message, hashlib.sha256).hexdigest()[:32]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _safe_code(error: Exception) -> str:
    """Return a parser error code only when it is a plain identifier.

    A few parser codes embed text taken from the payload (a frame name). That
    is never echoed to the client or written to the log.
    """
    code = str(error)
    return code if _ERROR_CODE.fullmatch(code) else "invalid_payload"


class Receiver:
    def __init__(
        self,
        config: ServiceConfig,
        *,
        limits: ParserLimits = DEFAULT_LIMITS,
        fetch: Fetch | None = None,
    ) -> None:
        self.config = config
        self._limits = limits
        self._data_dir = config.storage.data_dir
        self._sources_path = self._data_dir / "sources.json"
        self._lookups_path = self._data_dir / "lookup_lists.json"
        self._index_path = self._data_dir / "wardrive.sqlite3"
        self._archive = ArchiveStore(self._data_dir / "archive")
        self._registry = SourceTokenRegistry()
        self._lookups = LookupLists(self._lookups_path, fetch)
        # Set at start when ``[events] first_seen`` is on and the key could be
        # read or made; ``None`` means no events are produced.
        self._first_seen: FirstSeenEvents | None = None
        self._db: WardriveDatabase | None = None
        # Why there is no index, while there is none. Set before ``_db`` is given up:
        # nothing new begins then, and what has begun is finished (:meth:`_all_done`).
        self._no_index: Refusal | None = None
        # The index whose files are kept open, also when it is not used any more.
        self._kept_open: WardriveDatabase | None = None
        # The disk kept the index from being opened, which may pass.
        self._is_to_try_again = False
        # What a newer release wrote (``state.Newer``), found at start.
        self._newer: tuple[Newer, ...] = ()
        # Counted by more than one worker: see :meth:`_count_bytes`.
        self._archive_bytes = 0
        self._bytes_lock = threading.Lock()
        # Names the texts that were searched for in the audit trail, if it could be read.
        self._audit_key: bytes | None = None
        self._executor: ThreadPoolExecutor | None = None
        self._readers: ThreadPoolExecutor | None = None
        self._checkers: ThreadPoolExecutor | None = None
        self._state_lock = asyncio.Lock()
        self._accept_lock = asyncio.Lock()
        self._purge_lock = asyncio.Lock()
        self._open_lock = asyncio.Lock()
        self._deletions = 0
        self._nothing_goes = asyncio.Event()
        self._nothing_goes.set()
        self._hold = Hold()
        #: What devices send while they listen.
        self.live = Live(
            self._data_dir / "live",
            run=self._run,
            store=self._store_live,
            describe=lambda line: About(**self._db.describe(line)) if self._db else About(),
        )
        #: What the detection modules make of it, and what people decide about that.
        self._finding_events = FindingEvents() if config.events.home_assistant_details else None
        self.detector = Detector(
            Decisions(self._data_dir / DECISIONS),
            database=lambda: self._db if self._no_index is None else None,
            read=lambda function, *args: self._ask_in(self._checkers, function, *args),
            change=self._run,
            has_room=lambda: room.free_bytes(self._data_dir) >= room.LOOKING,
            events=self._finding_events,
        )
        # The names of the app's own devices that sent something since the start.
        self._own: dict[str, str] = {}
        self._erasing: asyncio.Task[None] | None = None
        self._checking: asyncio.Task[None] | None = None
        self._looking: asyncio.Task[None] | None = None
        self._opening: asyncio.Task[None] | None = None
        self._rebuilding: asyncio.Task[None] | None = None
        self._rebuilt: dict[str, Any] = {"state": "none"}
        # Something in the index could not be read, though the disk works.
        self._is_suspect = False
        self._is_stopping = False
        # What an upload was refused for: how much more than the least has to be free on
        # the disk, and how much smaller than its limit the archive with its index has to
        # be, until uploads count as taken again (:meth:`_is_disk_full`, :meth:`_is_full`).
        self._wanted_room = 0
        self._wanted_quota = 0
        self._last_purge: dict[str, Any] | None = None
        self._accepted = 0
        self._duplicates = 0
        self._started_at = time.time()

    # -- lifecycle ---------------------------------------------------------

    @asynccontextmanager
    async def _asked_for(self) -> AsyncIterator[None]:
        """Around a change that somebody asked for, if it needs the index.

        Refused at once if there is none, or if a backup is being made, instead of letting
        somebody wait for minutes. Once it has begun, all of its steps are done.
        """
        self._require_index()
        if self._hold.is_on:
            raise Unavailable(BACKUP_RUNNING)
        async with self._hold.change():
            yield

    async def _all_done(self) -> None:
        """Wait until every change that has begun is done with the index."""
        await self._nothing_goes.wait()
        await self._hold.settled()

    async def _run(self, function: Callable[..., _T], *args: Any) -> _T:
        """Run what may change something. Waits while a backup is being made."""
        async with self._hold.change():
            if self._executor is None:
                raise RuntimeError("receiver is not started")
            try:
                return await asyncio.get_running_loop().run_in_executor(
                    self._executor, function, *args
                )
            except sqlite3.Error as err:
                self._suspect(err)
                raise
            finally:
                self._look_soon()
                self._erase_soon()

    async def _ask(self, function: Callable[..., _T], *args: Any) -> _T:
        """Run what only reads. Nothing that waits for a writer may be run here."""
        return await self._ask_in(self._readers, function, *args)

    async def _ask_in(
        self, pool: ThreadPoolExecutor | None, function: Callable[..., _T], *args: Any
    ) -> _T:
        if pool is None:
            raise RuntimeError("receiver is not started")
        try:
            return await asyncio.get_running_loop().run_in_executor(pool, function, *args)
        except sqlite3.Error as err:
            self._suspect(err)
            self._look_soon()
            raise

    def _erase_soon(self) -> None:
        """Finish what a change could not, because somebody was reading the index.

        Whatever changed the index, what it replaced or deleted has to go from the disk,
        and the write-ahead log with it (``WardriveDatabase.empty_log_sync``).
        """
        if self._db is None or not self._db.log_is_left or self._executor is None:
            return
        if self._erasing is None or self._erasing.done():
            self._erasing = asyncio.create_task(self._erase(self._db, self._executor))

    async def _erase(self, database: WardriveDatabase, pool: ThreadPoolExecutor) -> None:
        loop = asyncio.get_running_loop()
        began = loop.time()
        pause = 0.1
        is_said = False
        while True:
            async with self._hold.change():
                if await loop.run_in_executor(pool, database.empty_log_sync):
                    break
            if not is_said and loop.time() - began > ERASE_WAIT:
                is_said = True
                _LOGGER.warning(
                    "somebody has been reading the index for long: what was deleted or replaced "
                    "meanwhile is not overwritten on the disk yet, and that is tried again"
                )
            await asyncio.sleep(pause)
            pause = min(2 * pause, ERASE_PAUSE)
        if is_said:
            _LOGGER.info("what was deleted from the index is overwritten on the disk now")

    async def _erased(self) -> None:
        """Wait for :meth:`_erase`, but not for ever.

        Also between the steps of a deletion, so that the log does not take up the disk
        while somebody reads for long.
        """
        if self._erasing is not None:
            await asyncio.wait({self._erasing}, timeout=ERASE_WAIT)

    async def start(self) -> None:
        """Open the state, the archive and the index; recover unindexed uploads."""
        # Two workers: one upload being parsed and indexed must not hold up the
        # small state writes behind every authenticated request.
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="receiver")
        # Two for reading: an export takes seconds, and the next question is not to wait.
        self._readers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="receiver-read")
        # Two for reading all of the index, which can take minutes: one for the receiver's
        # own look, one for an administrator's.
        self._checkers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="receiver-check")
        try:
            recovery = await self._run(self._start_sync)
        except BaseException:
            await self.stop()
            raise
        for item in self._newer:
            _LOGGER.error(
                "a newer release wrote the data of this part, and it is left as it is: "
                "part=%s version=%d newest_known=%d",
                item.part,
                item.found,
                item.known,
            )
        if self.refusal == NEWER_DATA:
            _LOGGER.error(
                "every upload is refused until the app is updated, which keeps everything, or a "
                "backup from before is restored, which removes every upload received since"
            )
        self._open_soon()
        self._look_soon(is_first=True)
        self.live.start()
        self.detector.start()
        _LOGGER.info(
            "receiver ready: sources=%d archive_bytes=%d recovered=%d quarantined=%d "
            "left_for_retry=%d archive_missing=%d",
            len(self._registry.sources),
            self._archive_bytes,
            recovery["indexed"],
            recovery["quarantined"],
            recovery["deferred"],
            recovery["missing"],
        )

    def _recover_sync(self, database: WardriveDatabase) -> dict[str, int]:
        """Index what a crash left unindexed and set aside what never will index.

        Four kinds of entry can be under ``incoming/`` without being in the
        index. An intact upload archived just before a crash is indexed now,
        before the listener can be asked to replay it. An entry that is
        damaged, that the indexer rejects, or that is a second copy of an upload
        which the index has, is quarantined: left in place it would be re-read at
        every start and counted against the archive quota for ever. An entry that
        failed only because the disk or the database did, or that could not be set
        aside, is left where it is and tried again at the next start.
        """
        aside = dict(self._archive.invalid_sync())
        left = self._set_aside_sync(aside)
        failures: dict[str, str] = {}
        recovery = database.restore_archive_sync(self._archive.root, failures)
        rejected: dict[Path, str] = {}
        for relative, kind in sorted(failures.items()):
            entry = self._archive.root / relative
            if kind == "storage":
                left.add(entry)
                _LOGGER.error("archived upload not indexed, storage error: path=%s", relative)
            elif entry not in left:
                rejected[entry] = "index_failed" if kind == "content" else kind
        left |= self._set_aside_sync(rejected)
        written = database.keep_annotations_sync(self._archive.folder_sync)
        if written["put_back"]:
            _LOGGER.warning(
                "notes and review states put back from the archive: observations=%d",
                written["put_back"],
            )
        if recovery["unplaced"]:
            _LOGGER.warning(
                "notes and review states in the archive fit no observation: count=%d",
                recovery["unplaced"],
            )
        if written["failed"]:
            _LOGGER.error(
                "notes and review states not written beside their uploads, which is tried again "
                "at the next start: uploads=%d",
                written["failed"],
            )
        if self._audit_key is None:
            # The disk had no room for it, perhaps, and has now.
            self._audit_key = self._audit_key_sync()
        database.rewrite_searches_sync(self._without_search)
        rewritten = database.canonicalise_receipt_times_sync()
        if rewritten:
            _LOGGER.warning("receipt times rewritten to UTC: uploads=%d", rewritten)
        rewritten = database.canonicalise_observation_times_sync()
        if rewritten:
            _LOGGER.warning("observation times rewritten to UTC: observations=%d", rewritten)
        return {
            "indexed": recovery["indexed"],
            "missing": recovery["missing"],
            "quarantined": len({*aside, *rejected} - left),
            "deferred": len(left),
        }

    def _set_aside_sync(self, entries: dict[Path, str]) -> set[Path]:
        """Quarantine entries of the archive, each for its reason. Return what is left."""
        done: Counter[str] = Counter()
        left = set()
        for entry, reason in entries.items():
            try:
                self._archive.quarantine_sync(entry, reason)
            except OSError as err:
                left.add(entry)
                _LOGGER.error(
                    "archive entry not quarantined: reason=%s error=%s", reason, err.strerror
                )
            else:
                done[reason] += 1
        for reason, count in sorted(done.items()):
            _LOGGER.warning("archive entries quarantined: reason=%s count=%d", reason, count)
        return left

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
            self._newer = self._newer_files_sync()
            self._first_seen = self._first_seen_sync()
            self._audit_key = self._audit_key_sync()
            self.detector.decisions.load_sync()
            recovery = self._open_sync()
            if not self._is_newer(INDEX):
                self.live.recover_sync()
            return recovery
        finally:
            os.umask(previous_umask)

    # -- the index: open, damaged, made anew ---------------------------------

    def _open_sync(self) -> dict[str, int]:
        """Open the index, and make it agree with the archive.

        Where that cannot be done now, the receiver starts all the same, says why
        (``_no_index``) and refuses uploads: an administrator can then see what is the
        matter, and what retention has to delete is deleted.
        """
        self._db = None
        self._let_go_sync()
        nothing = dict.fromkeys(("indexed", "missing", "quarantined", "deferred"), 0)
        for is_second_attempt in (False, True):
            try:
                settle_sync(self._index_path, self._archive)
                # Constructed here, on a worker thread: the constructor loads the
                # offline registries from disk and refuses to run on an event loop.
                database = WardriveDatabase(
                    self._index_path, lookup_lists=self._lookups.effective_sync()
                )
                database.initialize_sync()
                self._archive.prepare_sync()
                recovery = self._recover_sync(database)
                database.put_decisions_sync(self.detector.decisions)
                database.keep_open_sync()
            except NewerIndexError as err:
                # The archive belongs to the index, so it is not touched either.
                self._newer = (Newer(INDEX, err.found, DB_SCHEMA_VERSION), *self._newer)
                self._no_index, self._is_to_try_again = NEWER_DATA, False
            except Exception as err:
                # Deliberately broad: whatever is in the file, there is something that an
                # administrator can do about it, and only while the receiver runs.
                if room.is_no_room(err, self._data_dir):
                    if not is_second_attempt:
                        self._purge_archive_sync()
                        continue
                    if self._no_index != NOT_ENOUGH_DISK_SPACE:
                        _LOGGER.error(
                            "the disk is full, so the index cannot be opened: uploads are refused, "
                            "and it is tried again every minute"
                        )
                    self._no_index, self._is_to_try_again = NOT_ENOUGH_DISK_SPACE, True
                elif isinstance(err, (OSError, StateError)):
                    raise
                else:
                    self._archive.prepare_sync()
                    if self._no_index != INDEX_DAMAGED:
                        self._give_up_index(f"{type(err).__name__}: {err}")
                    # Where it was the disk that failed, and not what is on it, that may pass.
                    self._is_to_try_again = isinstance(
                        err, sqlite3.OperationalError
                    ) and not is_damage(err)
            else:
                self._db, self._no_index, self._is_to_try_again = database, None, False
                self._kept_open = database
            break
        self._measure_sync()
        return recovery if self._db is not None else nothing

    def _let_go_sync(self) -> None:
        """Close the index. Before its file is moved: SQLite deletes its log by the name."""
        if self._kept_open is not None:
            self._kept_open.close_sync()
            self._kept_open = None

    def _is_ours_sync(self) -> bool:
        """Whether the archive belongs to an index that no newer release has written.

        Asked in a way that needs no room, for when the index cannot be opened for want
        of it. One that is damaged is ours: it is made anew by this release.
        """
        if not self._index_path.exists():
            return True
        try:
            return version_of(self._index_path) <= DB_SCHEMA_VERSION
        except sqlite3.Error as err:
            return is_damage(err)

    def _purge_archive_sync(self, now: datetime | None = None) -> tuple[int, int, int]:
        """Delete what is past its period, without asking the index.

        Return (uploads, bytes, quarantined entries). The rows of these uploads go with
        the next run of retention that has an index.
        """
        moment = now or datetime.now(UTC)
        storage = self.config.storage
        count = freed = expired = 0
        if not self._is_ours_sync():
            return 0, 0, 0
        try:
            expired, _ = self._tidy_sync(moment - timedelta(days=storage.quarantine_days))
            count, freed, failed = self._archive.expire_sync(
                moment - timedelta(days=storage.retention_days), self.detector.decisions.held()
            )
            if failed:
                _LOGGER.error("retention could not delete uploads: count=%d", failed)
        except OSError as err:
            _LOGGER.error("retention could not delete from the archive: error=%s", err.strerror)
        self._measure_sync()
        return count, freed, expired

    def _open_soon(self) -> None:
        """Go on trying, if it was the disk that kept the index from being opened."""
        if self._is_to_try_again and (self._opening is None or self._opening.done()):
            self._opening = asyncio.create_task(self._open_when_it_can_be())

    async def _open_when_it_can_be(self) -> None:
        while self._is_to_try_again:
            await asyncio.sleep(ROOM_PAUSE)
            try:
                async with self._open_lock, self._hold.change(), self._accept_lock:
                    if self._is_to_try_again and self._no_index != INDEX_BEING_REBUILT:
                        await self._run(self._open_sync)
            except (OSError, StateError) as err:
                _LOGGER.error("the index could not be opened: error=%s", type(err).__name__)
        if self._db is not None:
            _LOGGER.info("the disk works again, and the index is open")
            self._look_soon(is_first=True)
            await self._finish_retention()

    def _suspect(self, err: BaseException) -> None:
        """Remember that something could not be read as it should be."""
        self._is_suspect = self._is_suspect or is_damage(err)

    def look_again(self) -> None:
        """Somebody has found a fault in the index: look all of it over."""
        self._is_suspect = True
        self._look_soon()

    def _look_soon(self, *, is_first: bool = False) -> None:
        """Look the index over in the background, at the start and when there is a reason."""
        if self._db is None or self._is_stopping or not (is_first or self._is_suspect):
            return
        if self._looking is None or self._looking.done():
            self._looking = asyncio.create_task(self._look(self._db))

    async def _look(self, database: WardriveDatabase) -> None:
        is_suspect, self._is_suspect = self._is_suspect, False
        problem = ""
        while not problem:  # It was ended by a deletion, and begins again after that.
            await self._nothing_goes.wait()
            try:
                problem = await self._ask_in(
                    self._checkers,
                    database.look_over_sync,
                    is_suspect,
                    lambda: self._is_stopping or not self._nothing_goes.is_set(),
                )
            except sqlite3.Error as err:
                _LOGGER.warning("the index could not be looked over: error=%s", type(err).__name__)
                return
        if problem == "ok" and self._db is database and not self._is_stopping:
            with suppress(sqlite3.Error):  # Then it is said after the next start.
                await self._run(database.say_all_filed_sync)
        elif self._db is database and self._no_index is None:
            self._give_up_index(problem)
            await self._all_done()
            if self._db is database:
                self._db = None

    @contextmanager
    def _deleting(self) -> Iterator[None]:
        """Around a deletion of many rows. Meanwhile nobody looks the whole index over.

        What is written stays in the write-ahead log for as long as somebody reads what was
        there before, so the log would take more and more of a disk that may be full.
        """
        self._deletions += 1
        self._nothing_goes.clear()
        try:
            yield
        finally:
            self._deletions -= 1
            if not self._deletions:
                self._nothing_goes.set()

    def _give_up_index(self, problem: str) -> None:
        self._no_index = INDEX_DAMAGED
        _LOGGER.error(
            "the index is damaged and is not used any more, and every upload is refused: an "
            "administrator can have it made anew from the archive, on the app's Dashboard page: "
            "%s",
            problem[:200],
        )

    @property
    def rebuilt(self) -> dict[str, Any]:
        """How far the index that is being made anew is, or what came of the last one."""
        return dict(self._rebuilt)

    async def about_rebuild(self) -> dict[str, Any]:
        """The same, with how much of the disk has to be free for it, and how much is."""
        free = await self._ask(room.free_bytes, self._data_dir)
        return {**self._rebuilt, "needed_bytes": self._needed_to_rebuild, "free_bytes": free}

    @property
    def _needed_to_rebuild(self) -> int:
        return self.config.storage.min_free_bytes + room.INDEX_FACTOR * self._archive_bytes

    async def rebuild(self, *, actor: str | None = None) -> dict[str, Any]:
        """Begin to make the index anew from the archive, and say so at once.

        Uploads are refused, and nothing can be looked at, until it is there.
        """
        if self._no_index in (NEWER_DATA, INDEX_BEING_REBUILT, NOT_ENOUGH_DISK_SPACE):
            raise Unavailable(self._no_index)
        if await self._ask(room.free_bytes, self._data_dir) < self._needed_to_rebuild:
            raise Unavailable(NOT_ENOUGH_DISK_SPACE)
        async with self._open_lock:  # Not while it is being tried to open the old one.
            if self._no_index == INDEX_BEING_REBUILT:
                raise Unavailable(INDEX_BEING_REBUILT)
            before = None if self._no_index else self._db, self._no_index
            self._no_index = INDEX_BEING_REBUILT
            self._rebuilt = {"state": "running", "uploads": 0, "done": 0}
            self._rebuilding = asyncio.create_task(self._rebuild(before, actor))
        return self.rebuilt

    async def _rebuild(
        self, before: tuple[WardriveDatabase | None, Refusal | None], actor: str | None
    ) -> None:
        _LOGGER.info("the index is being made anew from the archive; uploads are refused meanwhile")
        try:
            # What had begun with the old index is finished with it.
            await self._all_done()
            self._db = None
            await self._run(self._purge_archive_sync)
            lists = await self._run(self._lookups.effective_sync)
            work = Rebuild(self._index_path, self._archive, lists)
            await self._run(work.begin_sync)
            is_done = False
            while not is_done:
                self._rebuilt.update(uploads=work.uploads, done=work.done)
                is_done = await self._run(work.index_some_sync, REBUILD_SECONDS)
                # It can take more than was reckoned: for some files, several times as much.
                if not await self._run(self._has_room_sync, 0):
                    raise OSError(errno.ENOSPC, "less is free than the receiver leaves alone")
            cutoff = datetime.now(UTC) - timedelta(days=self.config.storage.retention_days)
            taken = await self._run(work.take_over_sync, cutoff, self._is_remembering)
            async with self._hold.change():
                await self._run(self._let_go_sync)
                await self._run(work.finish_sync)
                await self._run(self._open_sync)
                if self._db is not None:
                    # It was looked over before it took the place of the old one.
                    await self._run(self._db.say_all_filed_sync)
        except Exception as err:
            # Deliberately broad: whatever went wrong, the receiver has to say so and to
            # go on with what it had.
            is_full = room.is_no_room(err, self._data_dir)
            code = NOT_ENOUGH_DISK_SPACE.code if is_full else "rebuild_failed"
            _LOGGER.error("the index could not be made anew: error=%s", type(err).__name__)
            await self._run(self._after_a_failed_rebuild_sync, before)
            # Not before: until then there is no index, and nothing to start again.
            self._rebuilt = {"state": "failed", "finished_at": _now(), "error": code}
            self._open_soon()
            return
        details: dict[str, Any] = {
            "uploads": work.done - work.failed - work.unreadable,
            "failed": work.failed,
            "unreadable": work.unreadable,
            **taken,
        }
        self._rebuilt = {"state": "done", "finished_at": _now(), **details}
        self._open_soon()
        _LOGGER.info(
            "the index has been made anew: %s",
            " ".join(f"{name}={count}" for name, count in details.items()),
        )
        if self._db is not None:
            if actor:
                details["actor"] = actor
            await self._audit("index_rebuilt", "service", "index", details)
            self.detector.look_soon()
            await self._finish_retention()

    def _after_a_failed_rebuild_sync(
        self, before: tuple[WardriveDatabase | None, Refusal | None]
    ) -> None:
        self._db, self._no_index = None, INDEX_DAMAGED
        try:
            discard_sync(self._index_path)
            is_there = self._index_path.exists()
            if is_there and (before[0] is None or before[0] is self._kept_open):
                self._db, self._no_index = before
            else:
                self._open_sync()  # One of the two is there, and whole.
        except (OSError, sqlite3.Error, StateError) as err:
            _LOGGER.error("the index could not be put back: error=%s", type(err).__name__)

    def _newer_files_sync(self) -> tuple[Newer, ...]:
        """The state files that a newer release wrote."""
        newer = []
        for part, path, known, key in (
            (NODES, self._sources_path, STORE_VERSION, "schema_version"),
            (SEARCHES, self.saved_searches_path, searches.FILE_VERSION, "version"),
            (LOOKUPS, self._lookups_path, lookups.FILE_VERSION, "version"),
        ):
            try:
                found = newer_version(read_json(path), known, key)
            except StateError:
                continue  # Said where the file is used.
            if found is not None:
                newer.append(Newer(part, found, known))
        return tuple(newer)

    def _is_newer(self, *parts: str) -> bool:
        return any(item.part in parts for item in self._newer)

    def _require_known(self, *parts: str) -> None:
        """Refuse what needs a part that a newer release wrote."""
        if self._is_newer(*parts):
            raise Unavailable(NEWER_DATA)

    def _require_index(self) -> None:
        """Refuse what needs the index, if there is none, before anything is changed."""
        if self._no_index is not None:
            raise Unavailable(self._no_index)

    @property
    def refusal(self) -> Refusal | None:
        """Why no upload can be stored now, whatever is in it; ``None`` if one can be.

        The index holds the uploads, and the file with the nodes counts them against
        their quota.
        """
        if self._no_index is not None:
            return self._no_index
        if self._is_newer(NODES):
            return NEWER_DATA
        return BACKUP_RUNNING if self._hold.is_on else None

    # -- room on the disk ----------------------------------------------------

    async def has_room(self, upload_bytes: int = 0) -> bool:
        """Whether an upload of this size leaves the system the room that it needs."""
        # Not with the readers: an upload is not to wait until somebody has read enough.
        return await self._ask_in(self._executor, self._has_room_sync, upload_bytes)

    def _has_room_sync(self, upload_bytes: int) -> bool:
        needed = room.UPLOAD_FACTOR * upload_bytes
        if room.free_bytes(self._data_dir) >= self.config.storage.min_free_bytes + needed:
            return True
        self._wanted_room = max(self._wanted_room, needed)
        return False

    def _is_disk_full(self, free: int) -> bool:
        """Whether uploads are refused for lack of room, with so many bytes free.

        That is so until an upload like the largest one refused could be stored. What is
        free goes up and down by itself, so there is a margin: an administrator is not to
        be told every other minute.
        """
        if self._no_index == NOT_ENOUGH_DISK_SPACE:
            return True
        if free >= self.config.storage.min_free_bytes + self._wanted_room:
            self._wanted_room = 0
            return False
        self._wanted_room = max(self._wanted_room, room.MARGIN)
        return True

    def _is_full(self, index_bytes: int) -> bool:
        """Whether uploads are refused because the archive and its index are at their limit."""
        held = self._archive_bytes + index_bytes
        if held + self._wanted_quota <= self.config.storage.max_archive_bytes:
            self._wanted_quota = 0
            return False
        return True

    # -- backups -------------------------------------------------------------

    @property
    def is_being_backed_up(self) -> bool:
        return self._hold.is_on

    async def begin_backup(self) -> bool:
        """Let nothing be written until :meth:`end_backup`. Return whether nothing is.

        An upload that is being stored is finished first, if that does not take long.
        """
        is_quiet = await self._hold.begin(BACKUP_WAIT)
        if not is_quiet:
            _LOGGER.warning(
                "a backup is being made, and something was still being written after %d seconds: "
                "the index in this backup may have to be made anew when it is restored",
                BACKUP_WAIT,
            )
            return False
        if self._db is not None and self._executor is not None:
            # So that what was deleted is not in the backup either.
            await asyncio.get_running_loop().run_in_executor(
                self._executor, self._db.empty_log_sync
            )
        _LOGGER.info("a backup is being made: uploads are refused until it is done")
        return True

    def end_backup(self) -> None:
        seconds = self._hold.end()
        if seconds is not None:
            _LOGGER.info("the backup is done: uploads are taken again after %d seconds", seconds)

    @property
    def nodes_are_newer(self) -> bool:
        """Whether there can be nodes that this release does not find."""
        return self._is_newer(NODES)

    def _first_seen_sync(self) -> FirstSeenEvents | None:
        """First-seen events, if switched on and the device key is usable.

        A key file that cannot be read or is not a key turns the events off
        (and says so) rather than stopping the receiver or replacing the key:
        uploads matter more than notifications about them.
        """
        events = self.config.events
        if not events.first_seen:
            return None
        try:
            key = load_or_create_key(self._data_dir / FIRST_SEEN_KEY)
        except StateError as err:
            _LOGGER.error("first-seen events are off: %s", err)
            return None
        _LOGGER.info("first-seen events are on: at most %d per upload", events.max_per_upload)
        return FirstSeenEvents(key, max_per_upload=events.max_per_upload)

    def _audit_key_sync(self) -> bytes | None:
        try:
            return load_or_create_key(self._data_dir / AUDIT_KEY)
        except StateError as err:
            _LOGGER.error("the audit trail does not say what was searched for: %s", err)
            return None

    async def stop(self) -> None:
        self._is_stopping = True
        await self.live.stop()
        await self.detector.stop()
        pools = self._executor, self._readers, self._checkers
        self._executor = self._readers = self._checkers = None
        for task in (
            self._erasing,
            self._checking,
            self._looking,
            self._opening,
            self._rebuilding,
        ):
            if task is not None:
                task.cancel()
        self.end_backup()
        for pool in pools:
            if pool is not None:
                await asyncio.get_running_loop().run_in_executor(None, pool.shutdown, True)
        if self._db is not None:
            # Nobody reads any more.
            await asyncio.get_running_loop().run_in_executor(None, self._db.empty_log_sync)
        await asyncio.get_running_loop().run_in_executor(None, self._let_go_sync)

    @property
    def archive_bytes(self) -> int:
        """Bytes the archive holds now (a running total, measured at start)."""
        return self._archive_bytes

    def _measure_sync(self) -> None:
        """Count the archive anew, where the running total can be off: after a fault."""
        with self._bytes_lock:
            self._archive_bytes = self._archive.size_bytes_sync()

    def _count_bytes(self, more: int) -> None:
        """The archive has grown by so much, or got smaller."""
        with self._bytes_lock:
            self._archive_bytes = max(0, self._archive_bytes + more)

    @property
    def saved_searches_path(self) -> Path:
        """Where the data views' saved searches are kept (``searches.py``)."""
        return self._data_dir / "saved_searches.json"

    @property
    def database(self) -> WardriveDatabase:
        """The index, for whoever has a question."""
        self._require_index()
        return self._index

    @property
    def _index(self) -> WardriveDatabase:
        """The same for a step of a change, also once it has been given up."""
        if self._db is None:
            self._require_index()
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
            if self.refusal is not None:
                raise IngestRejected.because(self.refusal)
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
            return await self._store(current, payload, content_type, idempotency_key)

    async def add_file(self, payload: bytes, *, actor: str | None = None) -> AcceptResult:
        """Store a file that an administrator chose on the app's page. It is read as strictly
        as any other, and what it is, the file says itself. The same file again is the same
        upload."""
        async with self._accept_lock:
            result = await self._store(BY_HAND, payload, None, hashlib.sha256(payload).hexdigest())
        if result.status == "accepted":
            details: dict[str, Any] = {"records": result.records}
            if actor:
                details["actor"] = actor
            await self._audit("upload_added", "upload", result.upload_id, details)
        return result

    async def take_live(self, session: Session, number: int, batch: Sequence[Any]) -> Taken:
        """Write a batch of a live link to the disk, if there is room for what it will become."""
        if (refusal := self.refusal) is not None:
            raise LiveRefused(refusal.code, refusal.retry_after)
        if not await self.has_room(MAX_BATCH_BYTES):
            raise LiveRefused(NOT_ENOUGH_DISK_SPACE.code, NOT_ENOUGH_DISK_SPACE.retry_after)
        return await self.live.take(session, number, batch)

    async def take_from_app(
        self, kind: str, one: str, name: str, key: str, number: int, batch: Sequence[Any]
    ) -> tuple[int | None, Taken]:
        """The same for what the app itself is told: by its Biscuits, boards and radios.

        They are no nodes and have no token. ``one`` stays the same for one of them, and so
        does the id that is made of it, which no node can have as well: theirs are drawn at
        random.
        """
        source_id = hashlib.sha256(f"app\0{kind}\0{one}".encode()).hexdigest()[:16]
        first = {"schema": lines.SCHEMA, "v": lines.VERSION, "t": lines.HELLO, "session": key}
        session = await self.live.join(source_id, name, first)
        self._own[source_id] = name
        taken = await self.take_live(session, number, batch)
        return session.next, taken

    async def _store_live(self, source_id: str, name: str, payload: bytes, key: str) -> bool:
        """Store a closed part of live data. Return whether that is done.

        It was confirmed when it arrived, so it is stored also when its device has been
        withdrawn since.
        """
        try:
            await self._make_room_for_live(len(payload))
            async with self._accept_lock:
                await self._store(Source(source_id, name, 0), payload, None, key)
        except (IngestRejected, Unavailable) as err:
            if isinstance(err, IngestRejected) and err.status < 500:
                raise ValueError(err.code) from None
            return False
        return True

    async def _make_room_for_live(self, more: int) -> None:
        """Delete the oldest live data where the archive is nearly full.

        A device that listens all day would fill it, and then nothing could be stored any
        more. What somebody uploaded as a file stays until its time is up.
        """
        most = int(self.config.storage.max_archive_bytes * LIVE_SHARE)
        for _ in range(MAX_ROOM_STEPS):
            held = self._archive_bytes + await self._run(self._index.size_sync)
            if held + room.UPLOAD_FACTOR * more <= most:
                return
            oldest = await self._run(
                self._index.oldest_upload_sync,
                lines.FORMAT,
                BY_HAND.source_id,
                self.detector.decisions.held(),
            )
            if oldest is None or not await self.delete_upload(oldest, action=MADE_ROOM):
                return

    async def _store(
        self, source: Source, payload: bytes, content_type: str | None, idempotency_key: str | None
    ) -> AcceptResult:
        """For whoever holds the lock and has made sure of the source."""
        if self.refusal is not None:
            raise IngestRejected.because(self.refusal)
        result = await self._run(self._accept_sync, source, payload, content_type, idempotency_key)
        if result.status == "accepted":
            self._accepted += 1
            self.detector.look_soon()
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
        database = self._index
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
                    int(existing["source_metadata"].get(SKIPPED_LINES, 0)),
                )

        # The whole payload is checked here, before any of it is kept (review finding S1).
        try:
            parsed = parse_upload(payload, content_type, self._limits)
        except PayloadError as err:
            code = _safe_code(err)
            raise IngestRejected(415 if code in _UNSUPPORTED_MEDIA else 400, code) from None

        if not self._has_room_sync(len(payload)):
            raise IngestRejected.because(NOT_ENOUGH_DISK_SPACE)
        try:
            held = self._archive_bytes + database.size_sync()
        except sqlite3.Error as err:
            self._suspect(err)
            _LOGGER.error("the index could not be measured: error=%s", type(err).__name__)
            raise IngestRejected(500, "storage_error") from None
        if held + len(payload) > self.config.storage.max_archive_bytes:
            self._wanted_quota = max(self._wanted_quota, len(payload))
            raise IngestRejected.because(ARCHIVE_QUOTA_EXCEEDED)

        received_at = datetime.now(UTC)
        metadata: dict[str, Any] = {
            "submission_id": upload_id,
            "received_at": received_at.isoformat(),
            "format": parsed.format,
            # A header can hold bytes that are no text.
            "content_type": (content_type or "").encode("ascii", "replace").decode()[:200],
            "payload_sha256": sha256,
            "payload_bytes": len(payload),
            "source_id": source.source_id,
            "source_name": source.name,
            "source_metadata": parsed.source_metadata,
        }
        # Archive first: once the raw upload is on disk a failed or interrupted
        # index can be redone from it.
        try:
            if idempotency_key is not None and self._archive.discard_leftover_sync(
                upload_id, payload
            ):
                self._measure_sync()
            relative, written = self._archive.write_sync(
                upload_id, received_at, parsed.format, payload, metadata
            )
        except OSError as err:
            self._measure_sync()
            _LOGGER.error("archive write failed: upload_id=%s error=%s", upload_id, err.strerror)
            raise IngestRejected(500, "storage_error") from None
        try:
            indexed = database.ingest_upload_sync(
                payload,
                metadata,
                relative,
                records=parsed.records,
                include_new_devices=self._first_seen is not None,
            )
        except Exception as err:
            # Deliberately broad. Whatever went wrong, nothing was acknowledged,
            # so nothing may stay: a 5xx must mean "not stored", or a retry
            # would store the upload twice and recovery would re-index an
            # archive the sender was told had failed.
            self._suspect(err)
            try:
                self._archive.remove_sync(relative)
            except OSError as removal:
                # It has left incoming/ (that is one rename) or it has not. If
                # not, a retry replaces it, or the next start indexes it.
                self._measure_sync()
                _LOGGER.error(
                    "discarded upload not fully removed: upload_id=%s error=%s",
                    upload_id,
                    removal.strerror,
                )
            _LOGGER.error(
                "index failed, upload discarded: upload_id=%s error=%s",
                upload_id,
                type(err).__name__,
            )
            raise IngestRejected(500, "storage_error") from None
        self._count_bytes(written)
        if self._first_seen is not None and not isinstance(indexed, int):
            # After the commit: an event never names an upload that was not kept.
            self._first_seen.add(indexed[1], indexed[1].more)
        return AcceptResult(
            "accepted",
            upload_id,
            indexed if isinstance(indexed, int) else indexed[0],
            parsed.format,
            sha256,
            parsed.source_metadata.get(SKIPPED_LINES, 0),
        )

    # -- retention -----------------------------------------------------------

    async def purge_expired(self, now: datetime | None = None) -> dict[str, Any]:
        """Delete every upload older than the retention period. Return a summary.

        Also deletes quarantined entries past their own period, and what a fault left
        in the archive's work folder. Safe to call at any time and from more than one
        place: runs do not overlap.

        Without an index the files of these uploads are deleted all the same, and the run
        is not complete: their rows are still in the index, wherever that is.

        Whoever takes the accept lock here is let through by the backup first. Uploads are
        refused while one is being made, and none is to wait for that lock instead.
        """
        moment = (now or datetime.now(UTC)).astimezone(UTC)
        cutoff = moment - timedelta(days=self.config.storage.retention_days)
        purged = 0
        freed = 0
        complete = False
        async with self._purge_lock:
            if self._no_index in (INDEX_DAMAGED, NOT_ENOUGH_DISK_SPACE):
                async with self._hold.change(), self._accept_lock:
                    purged, freed, quarantine_expired = await self._run(
                        self._purge_archive_sync, moment
                    )
                return self._purged(moment, cutoff, purged, freed, quarantine_expired, False)
            with ExitStack() as while_rows_go:
                for number in range(PURGE_MAX_BATCHES):
                    async with self._hold.change(), self._accept_lock:
                        if number and self._no_index is not None:  # It is given up.
                            return self._purged(moment, cutoff, purged, freed, 0, False)
                        count, batch_freed, outcome = await self._run(
                            self._purge_batch_sync, cutoff
                        )
                    purged += count
                    freed += batch_freed
                    if outcome != "more":
                        complete = outcome == "done"
                        break
                    if not number:
                        while_rows_go.enter_context(self._deleting())
                    await self._erased()
            await self._erased()
            quarantine_cutoff = moment - timedelta(days=self.config.storage.quarantine_days)
            async with self._hold.change(), self._accept_lock:
                quarantine_expired, tidy = await self._run(self._tidy_sync, quarantine_cutoff)
                is_audit_done = await self._run(
                    self._forget_audit_sync, moment - timedelta(days=AUDIT_DAYS)
                )
            are_devices_done = await self._forget_devices(moment)
            await self._forget_decisions()
            complete = complete and tidy and is_audit_done and are_devices_done
        return self._purged(moment, cutoff, purged, freed, quarantine_expired, complete)

    async def _forget_devices(self, moment: datetime) -> bool:
        """Forget the devices that were remembered for long enough. Return whether all are."""
        days = self.config.storage.remember_devices_days
        cutoff = moment - timedelta(days=days) if days else None
        for _ in range(PURGE_MAX_BATCHES):
            async with self._hold.change():
                if self._db is None:
                    return False
                try:
                    if await self._run(
                        self._db.forget_devices_sync, cutoff, time.monotonic() + DELETE_SECONDS
                    ):
                        return True
                except sqlite3.Error as err:
                    _LOGGER.error("retention left devices: error=%s", type(err).__name__)
                    return False
            await self._erased()
        return False

    async def _forget_decisions(self) -> None:
        """Forget what was decided about findings that nothing speaks for any more."""
        async with self._hold.change():
            if self._db is None:
                return
            try:
                # Before all were looked at again, a finding can be missing for that alone.
                if await self._run(self._db.count_waiting_sync):
                    return
                there = await self._run(self._db.finding_keys_sync)
                await self._run(self.detector.decisions.tidy_sync, there)
            except (OSError, sqlite3.Error, Unreadable) as err:
                _LOGGER.error("retention left decisions: error=%s", type(err).__name__)

    async def _finish_retention(self) -> None:
        """Do what the last run could not do without an index, now that there is one."""
        if self._last_purge is not None and not self._last_purge["complete"]:
            with suppress(Unavailable):  # It is gone again: the next run says so.
                await self.purge_expired()

    def _purged(
        self,
        moment: datetime,
        cutoff: datetime,
        purged: int,
        freed: int,
        quarantine_expired: int,
        complete: bool,
    ) -> dict[str, Any]:
        summary: dict[str, Any] = {
            "ran_at": moment.isoformat(timespec="seconds"),
            "cutoff": cutoff.isoformat(timespec="seconds"),
            "uploads_purged": purged,
            "bytes_freed": freed,
            "quarantine_expired": quarantine_expired,
            "complete": complete,
        }
        self._last_purge = summary
        _LOGGER.log(
            logging.INFO if complete else logging.WARNING,
            "retention run: purged=%d bytes_freed=%d quarantine_expired=%d complete=%s",
            purged,
            freed,
            quarantine_expired,
            complete,
        )
        return summary

    @property
    def _is_remembering(self) -> bool:
        return self.config.storage.remember_devices_days > 0

    def _purge_batch_sync(self, cutoff: datetime) -> tuple[int, int, str]:
        """Delete one batch of expired uploads. Return (count, bytes, outcome).

        The outcome is ``"done"`` when nothing expired is left, ``"more"`` when
        there can be more to do, and ``"failed"`` when the run must stop: retention
        deletes oldest first and does not step over an upload it could not
        delete, so a failure is reported, never skipped.

        The archive goes first, then the index row. A crash in between leaves
        a row whose archive is gone, which the next run deletes. The other
        order would leave an archive with no row, and recovery would index it
        again: the purged upload would come back. An upload with many observations
        takes several batches, and its row goes with the last of them.
        """
        database = self._index
        until = time.monotonic() + DELETE_SECONDS
        try:
            rows = database.uploads_received_before_sync(
                cutoff, PURGE_BATCH, self.detector.decisions.held()
            )
        except sqlite3.Error as err:
            self._suspect(err)
            _LOGGER.error("retention could not read the index: error=%s", type(err).__name__)
            return 0, 0, "failed"
        purged = 0
        freed = 0
        for row in rows:
            upload_id = str(row["upload_id"])
            try:
                released = self._archive.remove_sync(str(row["archive_relative_path"]))
            except ValueError:
                # The index names a path that is not an archived upload. No
                # file is touched on its word; the row itself is still expired.
                released = 0
                _LOGGER.warning(
                    "retention: no archive at the indexed path: upload_id=%s", upload_id
                )
            except OSError as err:
                self._measure_sync()
                _LOGGER.error(
                    "retention stopped, archive not removed: upload_id=%s error=%s",
                    upload_id,
                    err.strerror,
                )
                return purged, freed, "failed"
            self._count_bytes(-released)
            freed += released
            try:
                if not database.delete_rows_sync(
                    upload_id, until, is_remembered=self._is_remembering
                ):
                    return purged, freed, "more"
                database.delete_upload_sync(upload_id, action="retention_purge")
            except sqlite3.Error as err:
                self._suspect(err)
                _LOGGER.error(
                    "retention stopped, index row not removed: upload_id=%s error=%s",
                    upload_id,
                    type(err).__name__,
                )
                return purged, freed, "failed"
            purged += 1
            if time.monotonic() >= until:
                return purged, freed, "more"
        return purged, freed, "more" if len(rows) == PURGE_BATCH else "done"

    def _tidy_sync(self, quarantine_cutoff: datetime) -> tuple[int, bool]:
        """Expire the quarantine, drop emptied day directories and clear the work folder.

        Return (quarantined entries deleted, whether everything due was).
        """
        try:
            is_clear = self._archive.clear_staging_sync()
            expired, failed = self._archive.expire_quarantine_sync(quarantine_cutoff)
            self._archive.prune_empty_days_sync()
            self.live.expire_sync(quarantine_cutoff.timestamp())
        except OSError as err:
            _LOGGER.error("retention could not tidy the archive: error=%s", err.strerror)
            return 0, False
        if failed:
            _LOGGER.error("retention could not delete quarantined entries: count=%d", failed)
        if not is_clear:
            _LOGGER.error("retention could not clear the archive's work folder")
        return expired, failed == 0 and is_clear

    def _forget_audit_sync(self, cutoff: datetime) -> bool:
        """Delete the entries of the audit trail whose time is up. Return whether that is done."""
        if self._db is None:
            return False
        try:
            forgotten = self._db.forget_audit_sync(cutoff)
        except sqlite3.Error as err:
            self._suspect(err)
            _LOGGER.error("retention could not tidy the audit trail: error=%s", type(err).__name__)
            return False
        if forgotten:
            _LOGGER.info("entries of the audit trail deleted: count=%d", forgotten)
        return True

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
        self._require_known(NODES)
        # The index as well: it holds the audit trail of these changes.
        async with self._asked_for():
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
            await self._audit(action, "source", target, details)
        if action in ("source_rotated", "source_revoked") or details.get("enabled") is False:
            self.live.cut(target)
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
        # ``None`` for what only the index and its archive can say.
        stats: dict[str, Any] = {}
        quarantined = quarantine_bytes = index_bytes = None
        is_damaged = False
        # It can be given up while this waits.
        database = self._db if self._no_index is None else None
        if database is not None:
            try:
                index_bytes = await self._ask(database.size_sync)
                stats = await self._ask(database.stats_sync, self._archive_bytes)
                quarantined, quarantine_bytes = await self._ask(
                    self._archive.quarantine_summary_sync
                )
            except (sqlite3.Error, OSError) as err:
                _LOGGER.warning("the status is incomplete: error=%s", type(err).__name__)
                # All of it is being looked over now (:meth:`_look`). Why wait for that?
                is_damaged = is_damage(err)
        free = await self._ask(room.free_bytes, self._data_dir)
        open_findings = stats.get("open_findings")
        return {
            "newer": {
                item.part: {"found": item.found, "known": item.known} for item in self._newer
            },
            # 1 for each reason to refuse uploads that an administrator can do something
            # about. The bridge puts them on the Overview page.
            "index_damaged": int(is_damaged or self._no_index == INDEX_DAMAGED),
            "index_being_rebuilt": int(self._no_index == INDEX_BEING_REBUILT),
            "disk_full": int(self._is_disk_full(free)),
            "quota_reached": int(index_bytes is not None and self._is_full(index_bytes)),
            "backup_running": int(self._hold.is_on),
            "index_bytes": index_bytes,
            "free_bytes": free,
            "min_free_bytes": self.config.storage.min_free_bytes,
            "uptime_seconds": int(time.time() - self._started_at),
            "sources": len(self._registry.sources),
            "accepted_since_start": self._accepted,
            "replayed_since_start": self._duplicates,
            "archive_bytes": self._archive_bytes,
            "max_archive_bytes": self.config.storage.max_archive_bytes,
            "uploads": stats.get("uploads"),
            "observations": stats.get("observations"),
            "integrity_warnings": stats.get("integrity_warnings"),
            "retention_days": self.config.storage.retention_days,
            "quarantine_days": self.config.storage.quarantine_days,
            "quarantined": quarantined,
            "quarantine_bytes": quarantine_bytes,
            "last_retention_run": self._last_purge,
            # 1 while first-seen events are produced; the bridge offers the
            # Home Assistant event entity only then.
            "first_seen_events": 1 if self._first_seen is not None else 0,
            # The same for the devices of the senders and the events of new findings.
            "home_assistant_details": 1 if self._finding_events is not None else 0,
            "open_findings": None if open_findings is None else sum(open_findings.values()),
            "open_findings_high": (
                None if open_findings is None else open_findings.get(Grade.HIGH.value, 0)
            ),
            # What a sender checks this receiver by. Read each time: it can be renewed.
            "certificate": await self._ask(
                describe, self.config.ingest.tls_cert, self.config.ingest.certificate
            ),
        }

    def take_first_seen(self) -> dict[str, Any]:
        """Events waiting for the bridge (``first_seen.py``); empty when off."""
        if self._first_seen is None:
            return {"events": [], "omitted": 0, "pending": 0}
        return self._first_seen.take()

    async def take_for_home_assistant(self) -> dict[str, Any]:
        """Every sender as it is now, and the new findings that wait (``home.py``)."""
        if self._finding_events is None:
            return {"senders": [], "findings": {"events": [], "omitted": 0, "pending": 0}}
        now = datetime.now(UTC)
        indexed = await self._ask(self.database.senders_sync, now - home.RECENT)
        sources = [
            *self._registry.list_sources(),
            *(
                {"source_id": source_id, "name": name, "enabled": True, "is_own": True}
                for source_id, name in self._own.items()
            ),
        ]
        within = home.RECENT.total_seconds()
        return {
            "senders": [
                home.sender(
                    source,
                    indexed.get(source["source_id"]) or InIndex(),
                    self.live.now(source["source_id"], within),
                    now,
                )
                for source in sources
            ],
            "findings": self._finding_events.take(),
        }

    async def diagnostics(self) -> dict[str, Any]:
        """A support document: settings, versions, counts and sizes only.

        See :mod:`diagnostics` for what may be in it and why. Each part that
        needs the disk or the index is read on its own, so a damaged index
        still yields a document (with that part listed as unavailable), and
        making one is written to the audit trail.
        """
        status = await self.status()
        refusal = self.refusal
        if refusal is None and status["disk_full"]:
            refusal = NOT_ENOUGH_DISK_SPACE
        elif refusal is None and status["quota_reached"]:
            refusal = ARCHIVE_QUOTA_EXCEEDED
        document: dict[str, Any] = {
            "schema": diagnostics.SCHEMA,
            "generated_at": diagnostics.now(),
            "versions": diagnostics.versions(),
            **diagnostics.configuration(self.config),
            "process": {
                "uptime_seconds": int(time.time() - self._started_at),
                "accepted_since_start": self._accepted,
                "replayed_since_start": self._duplicates,
                "archive_bytes": self._archive_bytes,
                "free_bytes": status["free_bytes"],
                "refusing_uploads": refusal.code if refusal is not None else "no",
            },
            "nodes": diagnostics.nodes(self._registry.list_sources()),
            "newer_data": diagnostics.newer_data(self._newer),
            "retention": diagnostics.retention(self._last_purge),
            diagnostics.PART_INDEX: None,
            diagnostics.PART_QUARANTINE: None,
            diagnostics.PART_FILES: None,
        }
        unavailable: list[str] = []

        async def part(name: str, read: Callable[[], Any]) -> None:
            try:
                document[name] = await self._ask(read)
            except (sqlite3.Error, OSError, Unavailable) as err:
                # The class of the failure, never its text: an operating
                # system error message carries a path.
                _LOGGER.warning("diagnostics: %s could not be read (%s)", name, type(err).__name__)
                unavailable.append(name)

        def read_quarantine() -> dict[str, int]:
            entries, size = self._archive.quarantine_summary_sync()
            return {"entries": entries, "bytes": size}

        await part(
            diagnostics.PART_INDEX,
            lambda: diagnostics.index(self.database.stats_sync(self._archive_bytes)),
        )
        await part(diagnostics.PART_QUARANTINE, read_quarantine)
        await part(diagnostics.PART_FILES, lambda: diagnostics.file_sizes(self._index_path))
        document["unavailable"] = unavailable

        # Recorded even though nothing personal is in it: "who took what out,
        # and when" has to be answerable for every kind of output.
        try:
            async with self._asked_for():
                document["audited"] = await self._audit(
                    "diagnostics_created",
                    "service",
                    "support_diagnostics",
                    {"schema": diagnostics.SCHEMA, "unavailable": unavailable},
                )
        except Unavailable as err:
            # Diagnostics are wanted most when the index is unwell, so this
            # does not refuse them. The gap is logged, and the document says
            # that it was not recorded.
            _LOGGER.error("audit row not written: action=diagnostics_created error=%s", err.code)
            document["audited"] = False
        return document

    # -- the indexed data, for the administration UI --------------------------

    async def read(self, function: Callable[..., _T], /, **kwargs: Any) -> _T:
        """Run one read on a worker, never on the event loop. No upload holds it up."""
        return await self._ask(functools.partial(function, **kwargs))

    async def look_over(self, function: Callable[..., _T], /, **kwargs: Any) -> _T:
        """Run one read of all the index, which may take minutes. Nobody waits for it."""
        return await self._ask_in(self._checkers, functools.partial(function, **kwargs))

    async def change(self, function: Callable[..., _T], /, **kwargs: Any) -> _T:
        """Run one change on a worker, never on the event loop."""
        async with self._asked_for():
            return await self._run(functools.partial(function, **kwargs))

    async def annotate(
        self,
        observation_id: int,
        *,
        note: str,
        review_status: str,
        map_excluded: bool,
        place: tuple[str, int] | None = None,
        actor: str | None = None,
    ) -> bool:
        """Write on an observation. Return whether there is one with this number.

        ``place`` is the upload that it is meant to be of, and its place there, if whoever
        writes knows them.
        """
        async with self._asked_for():
            grown = await self._run(
                functools.partial(
                    self._annotate_sync,
                    observation_id,
                    note=note,
                    review_status=review_status,
                    map_excluded=map_excluded,
                    folder_of=self._archive.folder_sync,
                    place=place,
                    actor=actor,
                )
            )
        return grown is not None

    def _annotate_sync(self, observation_id: int, **what: Any) -> int | None:
        # The archive is not measured while a file in it is written and not yet counted.
        with self._bytes_lock:
            try:
                grown: int | None = self._index.update_observation_sync(observation_id, **what)
            except ObservationChanged:
                raise AdminError(409, "observation_changed") from None
            except (OSError, sqlite3.Error) as err:
                if room.is_no_room(err, self._data_dir):
                    raise Unavailable(NOT_ENOUGH_DISK_SPACE) from None
                if isinstance(err, sqlite3.Error):
                    raise
                raise StateError(f"cannot write beside an upload: {err.strerror}") from err
            self._archive_bytes = max(0, self._archive_bytes + (grown or 0))
        return grown

    # -- findings ----------------------------------------------------------

    async def finding(self, key: str) -> dict[str, Any] | None:
        """A finding with its reasons, and with what people wrote on it."""
        found = await self.read(self._index.finding_sync, key=key)
        if found is None:
            return None
        decision = self.detector.decisions.of(key)
        notes = [{"at": note.at, "actor": note.actor, "text": note.text} for note in decision.notes]
        return {
            **found,
            "decided_at": decision.at or None,
            "notes": notes,
            "uploads_held": len(decision.uploads),
        }

    async def detection(self) -> dict[str, Any]:
        """The modules: what each needs and looks for, and how it does."""
        about = {one["name"]: one for one in self.detector.about()}
        return {
            "modules": [{**module, **about[module["name"]]} for module in catalogue()],
            "last_run": self.detector.last_run,
            "waiting": await self.read(self._index.count_waiting_sync),
            "decisions_readable": self.detector.decisions.is_readable,
        }

    async def decide(
        self, key: str, *, status: str | None, note: str, actor: str | None = None
    ) -> bool:
        """Say what a finding is, or write a note on it. Return whether there is one."""
        async with self._asked_for():
            return await self._run(self._decide_sync, key, status, note, actor or "")

    def _decide_sync(self, key: str, status: str | None, note: str, actor: str) -> bool:
        try:
            is_there: bool = self._index.decide_sync(
                key, self.detector.decisions, status=status, note=note, actor=actor
            )
        except TooMany as err:
            raise AdminError(409, f"too_many_{err}") from None
        except Unreadable:
            raise AdminError(503, "decisions_unreadable") from None
        except OSError as err:
            if room.is_no_room(err, self._data_dir):
                raise Unavailable(NOT_ENOUGH_DISK_SPACE) from None
            raise StateError(f"cannot write what was decided: {err.strerror}") from err
        return is_there

    async def _audit(
        self, action: str, target_type: str, target_id: str, details: dict[str, Any]
    ) -> bool:
        """Write one audit row. Return whether it was written; log if not."""
        try:
            await self._run(self._index.audit_action_sync, action, target_type, target_id, details)
        except sqlite3.Error as err:
            safe_target_id = target_id.replace("\r", "").replace("\n", "")
            _LOGGER.error(
                "audit row not written: action=%s target=%s error=%s",
                action,
                safe_target_id,
                type(err).__name__,
            )
            return False
        return True

    async def delete_upload(
        self, upload_id: str, *, actor: str | None = None, action: str = "delete_upload"
    ) -> bool:
        """Delete one upload: its archived bytes, then its index rows. Audited.

        Returns ``False`` if there is no such upload. Takes the accept lock for the file,
        like retention, so an upload is never deleted while it is being replayed. Not for
        the rows: the upload is known until the last of them, so it is answered as one that
        was sent before, and a step need not wait until another upload is stored. A backup
        can come in between.
        """
        with self._deleting():
            async with self._asked_for(), self._accept_lock:
                upload = await self._run(self._index.get_upload_sync, upload_id)
                if not await self._run(self._delete_original_sync, upload_id):
                    return False
            if upload is not None and action != MADE_ROOM:
                self.live.shown.forget(str(upload["source_id"]))
            while not await self._run(self._delete_indexed_sync, upload_id, actor, action):
                await self._erased()
        await self._erased()
        return True

    def _delete_original_sync(self, upload_id: str) -> bool:
        row = self._index.get_upload_sync(upload_id)
        if row is None:
            return False
        # Archive first, then the row, for the reason retention does it in this
        # order: a crash in between leaves a row with no archive, which a second
        # delete removes, never an archive with no row that recovery would bring
        # back.
        try:
            released = self._archive.remove_sync(str(row["archive_relative_path"]))
        except ValueError:
            released = 0
            _LOGGER.warning("delete: no archive at the indexed path: upload_id=%s", upload_id)
        except OSError as err:
            self._measure_sync()
            _LOGGER.error(
                "delete refused, archive not removed: upload_id=%s error=%s",
                upload_id,
                err.strerror,
            )
            raise AdminError(500, "archive_not_removed") from None
        self._count_bytes(-released)
        return True

    def _delete_indexed_sync(self, upload_id: str, actor: str | None, action: str) -> bool:
        """Delete some of an upload's rows. Return whether nothing of it is left."""
        database = self._index
        try:
            # What somebody deletes is forgotten. What had to go to make room is not.
            is_remembered = self._is_remembering and action == MADE_ROOM
            if not database.delete_rows_sync(
                upload_id, time.monotonic() + DELETE_SECONDS, is_remembered=is_remembered
            ):
                return False
            database.delete_upload_sync(upload_id, action=action, actor=actor)
        except sqlite3.Error as err:
            self._suspect(err)
            _LOGGER.error(
                "delete incomplete, index row not removed: upload_id=%s error=%s",
                upload_id,
                type(err).__name__,
            )
            raise AdminError(500, "index_not_updated") from None
        _LOGGER.info("upload deleted: action=%s upload_id=%s", action, upload_id)
        return True

    async def original(self, upload_id: str, *, actor: str | None = None) -> OriginalPayload:
        """Locate an upload's archived bytes for the operator to download.

        Each hand-out is audited before it is allowed: the payload carries
        device addresses, network names and positions, and "who took what out,
        and when" must be answerable. If the audit row cannot be written, the
        download is refused rather than made unrecorded.
        """
        found = await self._ask(self._original_sync, upload_id)
        details: dict[str, Any] = {"sha256": found.sha256, "bytes": found.size}
        if actor:
            details["actor"] = actor
        async with self._asked_for():
            if not await self._audit("upload_downloaded", "upload", upload_id, details):
                raise AdminError(500, "audit_not_written")
        return found

    def _original_sync(self, upload_id: str) -> OriginalPayload:
        row = self.database.get_upload_sync(upload_id)
        if row is None:
            raise AdminError(404, "upload_not_found")
        path = self._archive.payload_path_sync(str(row["archive_relative_path"]))
        if path is None:
            raise AdminError(410, "archive_missing")
        return OriginalPayload(
            path=path,
            size=path.stat().st_size,
            payload_format=str(row["format"]),
            sha256=str(row["sha256"]),
        )

    async def reindex(self, *, actor: str | None = None) -> dict[str, int]:
        """Index archived uploads the index lacks; set aside what never will index.

        The same recovery the receiver runs at every start, on demand. Under the
        accept lock, so no upload is half-written while it looks. After the answer
        every file is compared with its digest (:meth:`_check`).
        """
        async with self._asked_for():
            async with self._accept_lock:
                recovery = await self._run(self._recover_sync, self._index)
                await self._run(self._measure_sync)
            details: dict[str, Any] = dict(recovery)
            if actor:
                details["actor"] = actor
            await self._audit("reindex", "service", "index", details)
        _LOGGER.info(
            "reindex: indexed=%d quarantined=%d left_for_retry=%d archive_missing=%d",
            recovery["indexed"],
            recovery["quarantined"],
            recovery["deferred"],
            recovery["missing"],
        )
        if self._checking is None or self._checking.done():
            self._checking = asyncio.create_task(self._check(actor))
        return recovery

    async def _check(self, actor: str | None) -> None:
        """Compare each file of the archive with its digest, and say so in the index.

        A step at a time: a large archive takes minutes, and uploads go on meanwhile.
        """
        counts: Counter[str] = Counter()
        after: str | None = ""
        try:
            while after is not None:
                async with self._hold.change(), self._accept_lock:
                    step = await self._run(
                        self._index.check_archive_sync, self._archive.root, after, CHECK_SECONDS
                    )
                after = step.pop("next")
                counts.update(step)
                await asyncio.sleep(CHECK_SECONDS)
        except (sqlite3.Error, AdminError) as err:
            _LOGGER.error("the check of the archive stopped: error=%s", type(err).__name__)
            return
        details: dict[str, Any] = dict(counts)
        if actor:
            details["actor"] = actor
        await self._audit("archive_checked", "service", "archive", details)
        _LOGGER.log(
            logging.WARNING if counts["mismatched"] or counts["missing"] else logging.INFO,
            "archive checked: verified=%d mismatched=%d missing=%d",
            counts["verified"],
            counts["mismatched"],
            counts["missing"],
        )

    # -- export ------------------------------------------------------------------

    async def export(
        self,
        *,
        fmt: str,
        profile: str,
        precision: int,
        filters: dict[str, Any],
        described: dict[str, str],
        actor: str | None = None,
    ) -> ExportDocument:
        """Serialise the matching observations under a privacy profile. Audited.

        Like an original download, an export takes captured data out of the
        receiver, so it is refused if its audit row cannot be written. The row
        holds the digest of what was handed out, which ties a file found later
        to the operator and the filters that produced it.
        """
        document = await self._ask(
            functools.partial(self._export_sync, fmt, profile, precision, filters)
        )
        details: dict[str, Any] = {
            "format": document.format,
            "profile": profile,
            "rows": document.rows,
            "matched": document.total,
            "bytes": len(document.body),
            "sha256": document.sha256,
            # As a query string: one plain value the audit view can show.
            "filters": self._without_search(urlencode(sorted(described.items()))),
        }
        if profile == SHARE_SAFE:
            details["coordinate_decimals"] = precision
        if actor:
            details["actor"] = actor
        action = "evidence_exported" if profile == EVIDENCE else "data_exported"
        async with self._asked_for():
            if not await self._audit(action, "observations", document.sha256[:16], details):
                raise AdminError(500, "audit_not_written")
        _LOGGER.info(
            "observations exported: profile=%s format=%s rows=%d",
            profile.replace("\r", "").replace("\n", ""),
            document.format.replace("\r", "").replace("\n", ""),
            document.rows,
        )
        return document

    def _without_search(self, filters: str) -> str:
        """The filters of an export as the audit trail keeps them.

        The text that was searched for can be an address or the name of a network, and the
        trail outlives every upload that had it. So a keyed digest stands there: the same
        text has the same one on this install, and says nothing to anybody without the key.
        """
        described = []
        for name, value in parse_qsl(filters, keep_blank_values=True):
            if name == "query":
                name = "query_hmac"
                value = _digest_of(value, self._audit_key) if self._audit_key else "unknown"
            described.append((name, value))
        return urlencode(described)

    def _export_sync(
        self, fmt: str, profile: str, precision: int, filters: dict[str, Any]
    ) -> ExportDocument:
        is_shared = profile == SHARE_SAFE
        kind = FORMATS[fmt]
        result = self.database.export_observations_sync(
            limit=MAX_EXPORT_ROWS,
            honour_opt_out=is_shared,
            with_place=kind.positions_only,
            for_wigle=kind.for_wigle,
            columns=kind.columns,
            **filters,
        )
        rows = result["items"]
        body, written = write_export(
            share_safe(rows, precision) if is_shared else evidence(rows),
            fmt,
            Stamp(profile, precision if is_shared else None),
        )
        return ExportDocument(
            body=body,
            format=fmt,
            rows=written,
            total=int(result["total"]),
            sha256=hashlib.sha256(body).hexdigest(),
        )

    # -- lookup lists and detection signatures ----------------------------------

    async def lookup_lists(self) -> list[dict[str, Any]]:
        return await self._ask(self._lookups.public_sync)

    async def _use_lookups(self, items: list[dict[str, Any]]) -> None:
        await self._run(self._index.reload_lookup_lists_sync, items)

    async def _audit_lookup(
        self, action: str, item: dict[str, Any], actor: str | None, **extra: Any
    ) -> None:
        details: dict[str, Any] = {
            "kind": item["kind"],
            "url": item["url"],
            "sha256": item["sha256"],
            "entries": len(item["entries"]),
            **extra,
        }
        if actor:
            details["actor"] = actor
        await self._audit(action, "lookup_list", item["id"], details)

    async def add_lookup_list(
        self, name: object, kind: object, url: object, pin: object, *, actor: str | None = None
    ) -> dict[str, Any]:
        """Fetch a pinned list, check it, store it and label new uploads with it.

        The fetch happens before any lock is taken; the store and the switch
        happen under the accept lock, so an upload being indexed is labelled
        with the lists before the change or after it, never a mixture.
        """
        self._require_index()
        new = LookupLists.check_new(name, kind, url, pin)
        await self._run(self._lookups.precheck_add_sync, new)
        digest, entries = await self._lookups.fetch(new)
        async with self._asked_for():
            async with self._accept_lock:
                items = await self._run(self._lookups.add_sync, new, digest, entries)
                await self._use_lookups(items)
            added = items[-1]
            await self._audit_lookup("lookup_list_added", added, actor)
        _LOGGER.info("lookup list added: kind=%s entries=%d", added["kind"], len(entries))
        return public_lookup_list(added)

    async def update_lookup_list(
        self, list_id: str, pin: object, *, actor: str | None = None
    ) -> dict[str, Any]:
        """Move a list to the version with a new pin. The old one stays if it fails."""
        self._require_index()
        checked = LookupLists.check_pin(pin)
        current = await self._run(self._lookups.precheck_update_sync, list_id)
        digest, entries = await self._lookups.fetch(
            {"kind": current["kind"], "url": current["url"], "expected_sha256": checked}
        )
        async with self._asked_for():
            async with self._accept_lock:
                previous, items = await self._run(
                    self._lookups.replace_sync, list_id, checked, digest, entries
                )
                await self._use_lookups(items)
            updated = next(item for item in items if item["id"] == list_id)
            await self._audit_lookup(
                "lookup_list_updated", updated, actor, previous_sha256=previous["sha256"]
            )
        _LOGGER.info("lookup list updated: kind=%s entries=%d", updated["kind"], len(entries))
        return public_lookup_list(updated)

    async def remove_lookup_list(self, list_id: str, *, actor: str | None = None) -> None:
        async with self._asked_for():
            async with self._accept_lock:
                removed, items = await self._run(self._lookups.remove_sync, list_id)
                await self._use_lookups(items)
            await self._audit_lookup("lookup_list_removed", removed, actor)
        _LOGGER.info("lookup list removed: kind=%s", removed["kind"])

    async def signatures(self) -> dict[str, Any]:
        """The detection rules in effect, where each came from, and the lookup sets."""
        database = self.database
        origins: dict[str, str] = {}
        for source in database.lookup_lists:
            if source.get("kind") == "classification_rules":
                for rule in source.get("entries", []):
                    origins.setdefault(str(rule.get("id")), str(source.get("name")))
        rules = [
            {
                "id": rule["id"],
                "technology": str(rule.get("technology") or "ANY"),
                "category": rule["category"],
                "confidence": rule.get("confidence"),
                "match": [
                    {key: match[key] for key in ("field", "operator", "value") if key in match}
                    for match in rule["match"]
                ],
                "origin": origins.get(str(rule["id"]), "built_in"),
            }
            for rule in database.rules[:MAX_SIGNATURES_SHOWN]
        ]
        sets = await self._ask(database.lookup_sets_sync)
        return {
            "lookup_sha256": database.lookup_sha256,
            "entries": database.lookup_counts,
            "rules": rules,
            "rules_total": len(database.rules),
            "lookup_sets": sets,
        }
