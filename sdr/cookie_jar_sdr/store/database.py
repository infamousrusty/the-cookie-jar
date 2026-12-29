"""The one connection to each database, on a thread of its own.

Every piece of work is one transaction. It is on the disk when the caller is told
so, and it is nowhere if it fails. A lock file keeps a second process out, because
two controllers would each believe that they alone hand out the radios.

There are two files. ``sdr.db`` has everything that somebody decided, and a backup is a
copy of it. ``history.db`` has what was heard. It grows and is written all the time, so it
must not hold anybody up who signs in or takes a radio.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import fcntl
import logging
import os
import re
import shutil
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Final

from . import audit, nodes
from .migrate import (
    APPLICATION_ID,
    HISTORY_ID,
    HISTORY_MIGRATIONS,
    MIGRATIONS,
    MigrationError,
    migrate,
    version_of,
)

log = logging.getLogger(__name__)

DATABASE: Final = "sdr.db"
HISTORY: Final = "history.db"
BACKUPS: Final = "backups"
#: Which copy of the data the database has settled in, if somebody else makes its backups.
SETTLED: Final = "settled"
#: How the name of a backup begins that somebody hands in, until it is in its place.
GIVEN: Final = "given-"
#: Files beside a database that can hold changes of it.
_LOGS: Final = ("-wal", "-journal")
#: Backups made before a migration. Those made by hand are never deleted here.
_KEPT: Final = 3


class StoreError(Exception):
    """The database cannot be opened, read or written."""


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path, isolation_level=None, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA trusted_schema = OFF")
    connection.execute("PRAGMA cell_size_check = ON")
    # What is deleted is overwritten, so a deleted entry is gone from the file.
    connection.execute("PRAGMA secure_delete = ON")
    return connection


def _sync_folder(folder: Path) -> None:
    handle = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _own(folder: Path, *paths: Path) -> None:
    """Give files that root has made in this folder to the owner of the folder."""
    if os.geteuid() == 0:
        owner = folder.stat()
        for path in paths:
            os.chown(path, owner.st_uid, owner.st_gid)


def _sync_file(path: Path) -> None:
    with path.open("rb") as handle:
        os.fsync(handle.fileno())


def _clear(folder: Path) -> None:
    """Remove what an earlier program did not finish, with its journals."""
    for name in ("*.partial*", "restoring.db*"):
        for path in folder.glob(name):
            path.unlink()


def _stamp() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%S%fZ")


def _write_copy(
    source: sqlite3.Connection,
    target: Path,
    damaged: str,
    finish: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """A whole copy in one file, readable by the owner only, without sign-ins.

    ``damaged`` is what to say if the source is not sound, and ``finish`` changes the
    copy before it counts.
    """
    partial = target.with_name(target.name + ".partial")
    os.close(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600))
    try:
        copy = _connect(partial)
        try:
            source.backup(copy)
            # Here and not in the source, because SQLite leaves a part of the check
            # out for a file that was opened for reading only.
            if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise StoreError(damaged)
            copy.execute("PRAGMA journal_mode = DELETE")
            # A backup lies about for longer than a sign-in lasts.
            copy.execute("DELETE FROM sign_ins")
            if finish is not None:
                finish(copy)
            copy.execute("VACUUM")
        finally:
            copy.close()
        _own(target.parent, partial)
        _sync_file(partial)
        partial.replace(target)
        _sync_folder(target.parent)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


class _Lock:
    """Held by whoever has the database open."""

    def __init__(self, folder: Path, name: str = DATABASE) -> None:
        path = (folder / name).with_suffix(".lock")
        self._handle = os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            _own(folder, path)
            fcntl.flock(self._handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self._handle)
            raise StoreError("another process has the database open") from None

    def release(self) -> None:
        os.close(self._handle)


class Database:
    """Opened once, by the controller."""

    _name: str = DATABASE
    _application = APPLICATION_ID
    #: An entry that was confirmed survives a power cut too.
    _synchronous = "FULL"

    def __init__(self, folder: Path, migrations: tuple[str, ...] = MIGRATIONS) -> None:
        self.folder = folder
        self._migrations = migrations
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="store")
        self._connection: sqlite3.Connection | None = None
        self._lock: _Lock | None = None
        self._closed = False
        #: Whether the last change could not be written, as on a full disk.
        self._failing = False

    async def open(self) -> None:
        """Lock, check, back up if a migration is due, migrate."""
        await self._on_thread(self._open)

    async def close(self) -> None:
        """For good. Closing twice does nothing."""
        if not self._closed:
            self._closed = True
            await self._on_thread(self._close)
            self._thread.shutdown(wait=True)

    async def run[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Do ``work`` as one transaction. It counts once this returns."""
        return await self._on_thread(lambda: self._transaction(work))

    async def backup(self, keep: int = 0) -> Path:
        """Write a backup now, and say where it lies. Of those that were asked for like this,
        ``keep`` stay, the new one among them. 0 keeps them all."""

        def write() -> Path:
            made = self._backup("manual")
            if keep:
                self._forget_backups("manual-*.db", made, keep)
            return made

        return await self._on_thread(write)

    async def check(self) -> None:
        """``StoreError`` if nothing can be written. Costs nothing while all is well."""
        if self._failing:
            # The same number again, but it has to reach the disk.
            await self.run(
                # nosemgrep - a number
                lambda c: c.execute(f"PRAGMA user_version = {version_of(c, self._application)}")
            )
            self._failing = False

    async def empty_log(self) -> None:
        """Take what was deleted out of the log as well. It would lie there until as much
        again has been written."""
        await self._on_thread(
            lambda: self._open_connection().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        )

    async def _on_thread[T](self, work: Callable[[], T]) -> T:
        try:
            return await asyncio.get_running_loop().run_in_executor(self._thread, work)
        except (sqlite3.Error, OSError, MigrationError) as exc:
            raise StoreError(f"{self._name}: {type(exc).__name__}: {exc}") from exc

    def _open(self) -> None:
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = _Lock(self.folder, self._name)
        path = self.folder / self._name
        try:
            os.close(os.open(path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600))
            connection = self._connection = _connect(path)
            present = version_of(connection, self._application)
            self._migrate(connection, present)
            connection.execute("PRAGMA journal_mode = WAL")
            # nosemgrep - a constant
            connection.execute(f"PRAGMA synchronous = {self._synchronous}")
        except BaseException:
            self._close()
            raise

    def _migrate(self, connection: sqlite3.Connection, present: int) -> None:
        _clear(self.folder)
        _clear(self.folder / BACKUPS)
        for path in self.folder.glob(f"{GIVEN}*.db*"):  # of a restore that was killed
            path.unlink()
        if 0 < present < len(self._migrations):
            step = f"before-v{present + 1}"
            made = self._backup(step)
            log.info("backup before migration: %s", made)
            # Only those of the same step. The others may still be needed if this
            # migration fails, however often it is tried.
            self._forget_backups(f"{step}-*.db", made)
            migrate(connection, present, self._migrations)
            self._forget_backups("before-v*.db", made)
        else:
            migrate(connection, present, self._migrations)

    def _close(self) -> None:
        if self._connection is not None:
            with contextlib.suppress(sqlite3.Error):
                self._connection.execute("PRAGMA optimize")
            self._connection.close()
            self._connection = None
        if self._lock is not None:
            self._lock.release()
            self._lock = None

    def _open_connection(self) -> sqlite3.Connection:
        if self._connection is None:
            raise StoreError("the database is not open")
        return self._connection

    def _transaction[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        connection = self._open_connection()
        before = connection.total_changes
        try:
            connection.execute("BEGIN IMMEDIATE")
            result = work(connection)
            connection.execute("COMMIT")
        except BaseException as exc:
            if isinstance(exc, sqlite3.OperationalError):
                self._failing = True
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        if self._failing and connection.total_changes != before:
            self._failing = False
        return result

    def _backup(self, kind: str) -> Path:
        folder = self.folder / BACKUPS
        folder.mkdir(mode=0o700, exist_ok=True)
        target = folder / f"{kind}-{_stamp()}.db"
        _write_copy(self._open_connection(), target, "the database is damaged; restore a backup")
        return target

    def _forget_backups(self, names: str, made: Path, kept: int = _KEPT) -> None:
        """Keep the one just made and the newest others. The version counts before the
        time, because the clock of a small computer may be wrong."""

        def age(path: Path) -> tuple[int, int]:
            number = re.match(r"before-v(\d+)", path.name)
            return int(number[1]) if number else 0, path.stat().st_mtime_ns

        others = sorted(
            (path for path in (self.folder / BACKUPS).glob(names) if path != made), key=age
        )
        for path in others[: max(0, len(others) - (kept - 1))]:
            path.unlink()


class History(Database):
    """What was heard. The last second of it can be lost in a power cut, and nobody has a
    copy, so it is gone when it is deleted."""

    _name = HISTORY
    _application = HISTORY_ID
    _synchronous = "NORMAL"

    def __init__(self, folder: Path) -> None:
        super().__init__(folder, HISTORY_MIGRATIONS)

    async def backup(self, keep: int = 0) -> Path:
        raise StoreError("the history has no backup")

    def _migrate(self, connection: sqlite3.Connection, present: int) -> None:
        migrate(connection, present, self._migrations, self._application)


def is_sound(folder: Path) -> bool:
    """Whether there is a database in this folder, and it is whole.

    It is looked at in a copy, because SQLite leaves a part of the check out for a file that
    was opened for reading only. A database of a newer program is whole as well.
    """
    path = (folder / DATABASE).resolve()
    with contextlib.closing(sqlite3.connect(":memory:")) as copy:
        try:
            source = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
            with contextlib.closing(source):
                source.backup(copy)
            return (
                version_of(copy) > 0
                and copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                and copy.execute("PRAGMA foreign_key_check").fetchone() is None
            )
        except (sqlite3.Error, MigrationError):
            return False


def restore(folder: Path, backup: Path) -> Path | None:
    """Put a backup in the place of the database, while no controller runs.

    Returns where the replaced database lies, if there was one. All sign-ins and
    tokens are over afterwards. Accounts are as they were when the backup was made.
    An interruption leaves either the old database or the new one.
    """
    try:
        if os.geteuid() == 0 and not folder.exists():
            # It would belong to root, and the controller could not use it.
            raise StoreError(f"there is no folder {folder}; make it for the user of the controller")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = _Lock(folder)
        try:
            return _restore(folder, backup)
        finally:
            lock.release()
    except (sqlite3.Error, OSError, MigrationError) as exc:
        raise StoreError(f"{type(exc).__name__}: {exc}") from exc


def settle(folder: Path, mark: str, copy: Path | None) -> Path | None:
    """Before each start where somebody else copies this whole folder into backups and back.

    ``mark`` is another one in each copy of the data that was put in place. The first time
    that it is new, the database is treated like one that ``restore`` has put here. Only then
    the mark is written down, so an interruption repeats this and leaves nothing out.

    The folder is copied while the controller writes. If the database is missing or damaged,
    ``copy`` takes its place. Returns where the damaged one lies.
    """
    restored = copy is not None and not is_sound(folder)
    replaced = restore(folder, copy) if copy is not None and restored else None
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = _Lock(folder)
        try:
            settled = folder / SETTLED
            if restored or not settled.exists() or settled.read_bytes() != mark.encode():
                if not restored:
                    _doubt(folder / DATABASE)
                _keep_mark(settled, mark)
        finally:
            lock.release()
    except (sqlite3.Error, OSError, MigrationError) as exc:
        raise StoreError(f"{type(exc).__name__}: {exc}") from exc
    return replaced


def _doubt(present: Path) -> None:
    """What ``_after_restore`` does, in the database that lies here, all of it or nothing."""
    if not present.exists():
        return
    connection = _connect(present)
    try:
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("BEGIN IMMEDIATE")
        version = version_of(connection)
        if version > len(MIGRATIONS):
            raise StoreError(f"the database has version {version}, and this program knows others")
        if version:
            connection.execute("DELETE FROM sign_ins")
            _after_restore(connection)
        connection.execute("COMMIT")
    finally:
        # Without the COMMIT nothing of it holds.
        connection.close()


def _keep_mark(settled: Path, mark: str) -> None:
    fresh = settled.with_name(settled.name + ".partial")
    fresh.unlink(missing_ok=True)
    handle = os.open(fresh, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600)
    with open(handle, "w", encoding="ascii") as file:
        file.write(mark)
    _own(settled.parent, fresh)
    _sync_file(fresh)
    fresh.replace(settled)
    _sync_folder(settled.parent)


def _after_restore(copy: sqlite3.Connection) -> None:
    # One that was removed since the backup would work again, and nobody would know.
    copy.execute("DELETE FROM tokens")
    if version_of(copy) >= 2:
        # The same holds for machines. An administrator lets each of them in again.
        nodes.doubt_all(copy)
    if version_of(copy) >= 5:
        # And for what was accepted: it may have been withdrawn since.
        copy.execute("DELETE FROM notices")
    audit.add_local(copy, "store.restore")


def _restore(folder: Path, backup: Path) -> Path | None:
    _clear(folder)
    fresh = folder / "restoring.db"
    source = sqlite3.connect(f"{backup.resolve().as_uri()}?mode=ro", uri=True)
    try:
        version = version_of(source)
        if not 1 <= version <= len(MIGRATIONS):
            raise StoreError(f"the backup has version {version}, and this program knows others")
        _write_copy(source, fresh, "the backup is damaged", _after_restore)
    finally:
        source.close()
    present = folder / DATABASE
    replaced = _set_aside(present) if present.exists() else None
    fresh.replace(present)
    _sync_folder(folder)
    return replaced


def _set_aside(present: Path) -> Path:
    """Copy the old database with its log, and then take the log away.

    A log that stayed would be read into the restored database. One that went before
    its changes are elsewhere would take the last changes of the old one with it.
    """
    aside = present.with_name(f"replaced-{_stamp()}.db")
    copies = {
        present.with_name(present.name + ending): aside.with_name(aside.name + ending)
        for ending in ("", *_LOGS)
        if present.with_name(present.name + ending).exists()
    }
    try:
        for path, copy in copies.items():
            os.close(os.open(copy, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600))
            shutil.copyfile(path, copy)
            _own(present.parent, copy)
            _sync_file(copy)
        _sync_folder(present.parent)
        _empty_log(present)
    except BaseException:
        for copy in copies.values():
            copy.unlink(missing_ok=True)
        raise
    for ending in (*_LOGS, "-shm"):
        present.with_name(present.name + ending).unlink(missing_ok=True)
    return aside


def _empty_log(present: Path) -> None:
    """Move everything from the log into the database, so that it is whole alone."""
    try:
        old = _connect(present)
        try:
            busy = old.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        finally:
            old.close()
    except sqlite3.DatabaseError as exc:
        # A damaged database is why somebody restores one. Anything else, such as a
        # full disk, ends it here.
        if exc.sqlite_errorcode & 0xFF not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            raise
        busy = False
    if busy:
        raise StoreError("another program has the database open")
