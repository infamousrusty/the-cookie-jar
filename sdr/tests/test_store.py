"""The database: whole changes, migrations, backups, one owner."""

from __future__ import annotations

import asyncio
import contextlib
import os
import resource
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from bench import full_disk

from cookie_jar_sdr.contracts import IdKind, SignalEvent, new_id, now
from cookie_jar_sdr.interface import Role
from cookie_jar_sdr.interface.scans import EventQuery
from cookie_jar_sdr.store import (
    SCHEMA_VERSION,
    Database,
    History,
    StoreError,
    accounts,
    audit,
    database,
    nodes,
    notices,
    signals,
)
from cookie_jar_sdr.store.database import is_sound, restore, settle
from cookie_jar_sdr.store.migrate import MIGRATIONS, MigrationError, statements
from cookie_jar_sdr.store.times import now_us

LATER = (*MIGRATIONS, "CREATE TABLE extra (x INTEGER) STRICT;\nINSERT INTO extra VALUES (1);\n")
#: The version that ``LATER`` leads to.
NEXT = len(LATER)


def with_database(folder: Path, work: Callable, migrations=MIGRATIONS):
    async def whole():
        store = Database(folder, migrations)
        await store.open()
        try:
            return await work(store)
        finally:
            await store.close()

    return asyncio.run(whole())


def add_alex(connection: sqlite3.Connection) -> str:
    user_id = new_id(IdKind.USER)
    accounts.add_user(connection, user_id, "alex", Role.ADMINISTRATOR, "hash", now_us())
    accounts.add_sign_in(
        connection,
        new_id(IdKind.SIGN_IN),
        user_id,
        b"s" * 32,
        now_us=now_us(),
        expires_us=now_us() + 10**9,
        most=5,
    )
    return user_id


def names(connection: sqlite3.Connection) -> list[str]:
    return [user.name for user in accounts.users(connection)]


def filled(folder: Path) -> None:
    with_database(folder, lambda store: store.run(add_alex))


def sign_ins(path: Path) -> int:
    with sqlite3.connect(path) as connection:
        (count,) = connection.execute("SELECT count(*) FROM sign_ins").fetchone()
    connection.close()
    return count


def test_a_new_database_is_private_and_safe_against_a_power_cut(tmp_path):
    folder = tmp_path / "state"

    async def look(store):
        def pragmas(connection):
            wanted = ("journal_mode", "synchronous", "foreign_keys", "secure_delete")
            return [connection.execute(f"PRAGMA {name}").fetchone()[0] for name in wanted]

        return await store.run(pragmas)

    assert with_database(folder, look) == ["wal", 2, 1, 1]
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "sdr.db").stat().st_mode) == 0o600


def test_work_that_fails_leaves_nothing(tmp_path):
    async def check(store):
        def half(connection):
            add_alex(connection)
            raise LookupError

        with pytest.raises(LookupError):
            await store.run(half)
        assert await store.run(names) == []

        def broken(connection):
            add_alex(connection)
            add_alex(connection)  # the name is there already

        with pytest.raises(StoreError, match="IntegrityError"):
            await store.run(broken)
        assert await store.run(names) == []

    with_database(tmp_path, check)


def test_a_process_that_is_killed_loses_nothing_that_was_confirmed(tmp_path):
    """The other process prints a number once it is told that the change counts."""
    program = """
import asyncio, sys
from pathlib import Path
from cookie_jar_sdr.store import Database, audit
async def main():
    store = Database(Path(sys.argv[1]))
    await store.open()
    for number in range(1_000_000):
        await store.run(lambda c: audit.add(c, at_us=number, actor="x", action="a.b"))
        print(number, flush=True)
asyncio.run(main())
"""
    writer = subprocess.Popen(
        [sys.executable, "-c", program, str(tmp_path)],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(Path(database.__file__).parents[2])},
    )
    assert writer.stdout
    for line in writer.stdout:
        if int(line) >= 50:
            break
    writer.kill()
    confirmed = max([50, *(int(line) for line in writer.stdout if line.endswith("\n"))])
    writer.wait()
    writer.stdout.close()

    async def count(store):
        return await store.run(lambda c: c.execute("SELECT max(at_us) FROM audit").fetchone()[0])

    assert with_database(tmp_path, count) >= confirmed


def test_only_one_process_has_the_database(tmp_path):
    async def check(store):
        with pytest.raises(StoreError, match="another process"):
            await Database(tmp_path).open()
        with pytest.raises(StoreError, match="another process"):
            restore(tmp_path, tmp_path / "x.db")
        assert await store.run(names) == []

    with_database(tmp_path, check)
    with_database(tmp_path, check)  # free again after the end


def test_a_database_that_is_not_open_says_so(tmp_path):
    with pytest.raises(StoreError, match="not open"):
        asyncio.run(Database(tmp_path).run(names))


# --- migrations ---


def test_every_older_version_becomes_the_present_one(tmp_path):
    for version in range(1, SCHEMA_VERSION + 1):
        folder = tmp_path / str(version)
        with_database(folder, lambda store: store.run(add_alex), MIGRATIONS[:version])
        assert with_database(folder, lambda store: store.run(names)) == ["alex"]


def test_a_backup_is_made_before_a_migration_and_works(tmp_path):
    filled(tmp_path)
    before = "before-v*.db"
    assert not list(tmp_path.glob(f"backups/{before}"))
    with_database(tmp_path, lambda store: store.run(names), LATER)
    (backup,) = tmp_path.glob(f"backups/{before}")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert sign_ins(backup) == 0

    # Back to the older program, with that backup.
    with pytest.raises(StoreError, match=f"version {NEXT}"):
        with_database(tmp_path, lambda store: store.run(names))
    replaced = restore(tmp_path, backup)
    assert replaced and replaced.exists()
    assert with_database(tmp_path, lambda store: store.run(names)) == ["alex"]


def test_no_backup_and_no_change_without_a_migration(tmp_path):
    filled(tmp_path)
    filled_at = (tmp_path / "sdr.db").read_bytes()
    with_database(tmp_path, lambda store: store.run(names))
    assert not (tmp_path / "backups").exists()
    assert (tmp_path / "sdr.db").read_bytes() == filled_at


@pytest.mark.parametrize(("keep", "left"), [(0, 4), (1, 1), (2, 2), (9, 4)])
def test_of_the_backups_that_something_asks_for_again_and_again_few_stay(tmp_path, keep, left):
    async def again_and_again(store):
        made = [await store.backup() for _ in range(3)]
        for number, path in enumerate(made):
            os.utime(path, (number, number))
        other = made[0].with_name("before-v1-x.db")
        other.touch()
        return [*made, await store.backup(keep)], other

    made, other = with_database(tmp_path, again_and_again)
    assert [path for path in made if path.exists()] == made[-left:]
    assert other.exists()


def test_three_backups_of_migrations_are_kept_and_all_made_by_hand(tmp_path):
    async def by_hand(store):
        for _ in range(5):
            await store.backup()

    with_database(tmp_path, by_hand)
    folder = tmp_path / "backups"
    for number in range(NEXT + 3):
        path = folder / f"before-v{number}-x.db"
        path.touch()
        os.utime(path, (number, number))
    with_database(tmp_path, lambda store: store.run(names), LATER)
    assert len(list(folder.glob("manual-*.db"))) == 5
    kept = {path.name for path in folder.glob("before-*.db")}
    before = {f"before-v{NEXT + 1}-x.db", f"before-v{NEXT + 2}-x.db"}
    assert before < kept
    [fresh] = kept - before
    assert fresh.startswith(f"before-v{NEXT}-2")


@pytest.mark.parametrize(
    "broken",
    [
        "CREATE TABLE extra (x INTEGER) STRICT;\nCREATE TABLE extra (x INTEGER) STRICT;\n",
        "CREATE TABLE extra (x INTEGER) STRICT;\nDELETE FROM users;\nSELECT nothing;\n",
        "CREATE TABLE extra (x INTEGER) STRICT;\nDELETE FROM",
        "PRAGMA defer_foreign_keys = ON;\nDELETE FROM users;\n"
        "INSERT INTO sign_ins VALUES ('a', 'nobody', zeroblob(32), 1, 1, 1, 1);\n",
    ],
)
def test_an_interrupted_migration_leaves_the_version_before(tmp_path, broken):
    filled(tmp_path)
    with pytest.raises(StoreError):
        with_database(tmp_path, lambda store: store.run(names), (*MIGRATIONS, broken))

    def state(connection):
        (version,) = connection.execute("PRAGMA user_version").fetchone()
        tables = connection.execute("SELECT count(*) FROM sqlite_schema WHERE name = 'extra'")
        return version, tables.fetchone()[0], names(connection)

    assert with_database(tmp_path, lambda store: store.run(state)) == (len(MIGRATIONS), 0, ["alex"])


def test_a_foreign_file_is_left_alone(tmp_path):
    path = tmp_path / "sdr.db"
    with sqlite3.connect(path) as other:
        other.execute("CREATE TABLE theirs (x)")
    other.close()
    before = path.read_bytes()
    with pytest.raises(StoreError, match="not a database of this platform"):
        with_database(tmp_path, lambda store: store.run(names))
    assert path.read_bytes() == before
    path.write_bytes(b"no database at all" * 100)
    with pytest.raises(StoreError):
        with_database(tmp_path, lambda store: store.run(names))


def test_a_damaged_database_is_not_migrated(tmp_path):
    filled(tmp_path)
    path = tmp_path / "sdr.db"
    whole = bytearray(path.read_bytes())
    whole[4096 * 2 : 4096 * 3] = os.urandom(4096)
    path.write_bytes(whole)
    with pytest.raises(StoreError):
        with_database(tmp_path, lambda store: store.run(names), LATER)
    assert path.read_bytes() == bytes(whole)


def test_a_database_that_opens_but_breaks_its_own_rules_is_damaged(tmp_path):
    filled(tmp_path)
    good = with_database(tmp_path, lambda store: store.backup())
    broken = tmp_path / "broken.db"
    broken.write_bytes(good.read_bytes())
    with contextlib.closing(sqlite3.connect(broken)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("UPDATE users SET role = 'king'")
        connection.commit()
    with pytest.raises(StoreError, match="the backup is damaged"):
        restore(tmp_path, broken)
    other = tmp_path / "other"
    other.mkdir()
    broken.rename(other / "sdr.db")
    with pytest.raises(StoreError, match="the database is damaged; restore a backup"):
        with_database(other, lambda store: store.run(names), LATER)
    assert list((other / "backups").iterdir()) == []


def test_a_damaged_backup_is_not_restored(tmp_path):
    filled(tmp_path)
    good = with_database(tmp_path, lambda store: store.backup())
    broken = tmp_path / "broken.db"
    whole = bytearray(good.read_bytes())
    # Within a page of a table, so that the file still opens.
    whole[4096 * 2 + 200 : 4096 * 3] = os.urandom(4096 - 200)
    broken.write_bytes(whole)
    with pytest.raises(StoreError):
        restore(tmp_path, broken)
    assert with_database(tmp_path, lambda store: store.run(names)) == ["alex"]


def test_a_script_is_split_into_its_statements():
    script = "-- a; b\nCREATE TABLE a (x TEXT CHECK (x <> ';'));\n-- end\nSELECT 1;\n-- last\n"
    assert len(list(statements(script))) == 2
    with pytest.raises(MigrationError):
        list(statements("SELECT 1; SELECT 2"))


# --- backup and restore ---


def test_a_restored_backup_has_everything_but_the_sign_ins(tmp_path):
    async def fill(store):
        user_id = await store.run(add_alex)
        await store.run(
            lambda c: accounts.add_token(
                c,
                *(new_id(IdKind.TOKEN), user_id, "One", Role.ADMINISTRATOR, b"t" * 32),
                now_us=now_us(),
                expires_us=now_us() + 10**12,
            )
        )
        path = await store.backup()
        await store.run(lambda c: accounts.remove_user(c, accounts.users(c)[0].user_id))
        return path

    backup = with_database(tmp_path, fill)
    replaced = restore(tmp_path, backup)

    def state(connection):
        # A token that was removed since the backup must not work again.
        events = [event.action for event in audit.page(connection, None, 10)]
        return names(connection), events, accounts.tokens(connection)

    assert with_database(tmp_path, lambda s: s.run(state)) == (["alex"], ["store.restore"], [])
    assert sign_ins(tmp_path / "sdr.db") == 0
    assert replaced
    with sqlite3.connect(replaced) as old:
        assert old.execute("SELECT count(*) FROM users").fetchone() == (0,)
    old.close()
    assert backup.exists()


def test_after_a_restore_the_notices_have_to_be_accepted_again(tmp_path):
    """What was withdrawn since the backup would hold again, and nobody would know."""

    async def fill(store):
        await store.run(
            lambda c: notices.accept(c, "listening", 1, now_us(), user_id="u", user_name="alex")
        )
        return await store.backup()

    restore(tmp_path, with_database(tmp_path, fill))
    assert (
        with_database(tmp_path, lambda s: s.run(lambda c: notices.accepted(c, "listening"))) is None
    )


def test_after_a_restore_every_machine_needs_a_yes_again(tmp_path):
    """One that was shut out since the backup would be let in, and nobody would know."""

    async def fill(store):
        def add(connection):
            nodes.local(connection, 1)
            for name, secret in (("Shed", b"a" * 32), ("Attic", b"b" * 32), ("Roof", b"c" * 32)):
                node = nodes.add_remote(
                    connection, name, secret, software="", machine="", now_us=now_us()
                )
                if name != "Attic":
                    nodes.admit(connection, node.node_id)
                if name == "Roof":
                    nodes.revoke(connection, node.node_id)
            nodes.add_enrolment(connection, b"d" * 32, "Cellar", now_us() + 10**9)

        await store.run(add)
        return await store.backup()

    restore(tmp_path, with_database(tmp_path, fill))

    def state(connection):
        assert nodes.by_secret(connection, b"c" * 32) is None
        joins = nodes.use_enrolment(connection, b"d" * 32, now_us())
        return joins, {row.name: row.admission.value for row in nodes.rows(connection)}

    assert with_database(tmp_path, lambda s: s.run(state)) == (
        None,
        {
            nodes.LOCAL_NAME: "admitted",
            "Shed": "pending",
            "Attic": "pending",
            "Roof": "revoked",
        },
    )


HERE, ELSEWHERE = "a" * 32, "b" * 32


def _trusting(folder: Path, name: str = "Shed") -> None:
    """A machine that is let in, a token, a notice that is accepted, and a sign-in."""

    async def fill(store):
        def add(connection):
            user_id = add_alex(connection) if not accounts.users(connection) else None
            node = nodes.add_remote(
                connection, name, name.encode() * 8, software="", machine="", now_us=now_us()
            )
            nodes.admit(connection, node.node_id)
            if user_id:
                connection.execute(
                    "INSERT INTO notices VALUES ('listening', 1, ?, ?, 'alex')", (now_us(), user_id)
                )

        await store.run(add)

    with_database(folder, fill)


def _trust(folder: Path) -> tuple[dict[str, str], int, int, int]:
    def state(connection):
        machines = {row.name: row.admission.value for row in nodes.rows(connection)}
        count = [
            connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("notices", "sign_ins")
        ]
        restores = connection.execute(
            "SELECT count(*) FROM audit WHERE action = 'store.restore'"
        ).fetchone()[0]
        return machines, *count, restores

    return with_database(folder, lambda store: store.run(state))


def _put_back(folder: Path, backup: Path, *, settled: bool = True) -> None:
    """As the Supervisor does it: everything is deleted, and then copied from the backup."""
    shutil.rmtree(folder)
    shutil.copytree(backup, folder)
    if not settled:
        (folder / "settled").unlink(missing_ok=True)


def test_a_backup_that_somebody_else_puts_back_is_noticed_once(tmp_path):
    """A machine that was shut out since would be let in again, and nobody would know."""
    live, backup = tmp_path / "live", tmp_path / "backup"
    settle(live, HERE, None)
    _trusting(live)
    before = _trust(live)
    assert before == ({"Shed": "admitted"}, 1, 1, 0)
    # Each start, and an update, which keeps the data.
    settle(live, HERE, None)
    settle(live, HERE, None)
    assert _trust(live) == before
    shutil.copytree(live, backup)

    _put_back(live, backup)
    settle(live, ELSEWHERE, None)
    after = ({"Shed": "pending"}, 0, 0, 1)
    assert _trust(live) == after
    # What an administrator decides now holds.
    _trusting(live, "Roof")
    settle(live, ELSEWHERE, None)
    assert _trust(live)[0] == {"Shed": "pending", "Roof": "admitted"}


def test_a_database_that_never_settled_is_doubted(tmp_path):
    _trusting(tmp_path)
    settle(tmp_path, HERE, None)
    assert _trust(tmp_path) == ({"Shed": "pending"}, 0, 0, 1)


@pytest.mark.parametrize("content", [b"", b"\xff\xfe", b"a" * 31])
def test_a_mark_that_is_damaged_counts_as_none(tmp_path, content):
    settle(tmp_path, HERE, None)
    _trusting(tmp_path)
    (tmp_path / "settled").write_bytes(content)
    settle(tmp_path, HERE, None)
    assert _trust(tmp_path)[0] == {"Shed": "pending"}
    assert (tmp_path / "settled").read_text() == HERE


@pytest.mark.parametrize("missing", [False, True])
def test_a_copy_takes_the_place_of_a_damaged_database_and_is_doubted_too(tmp_path, missing):
    _trusting(tmp_path)
    copy = with_database(tmp_path, lambda store: store.backup())
    settle(tmp_path, HERE, copy)
    assert _trust(tmp_path)[3] == 1
    if missing:
        (tmp_path / "sdr.db").unlink()
    else:
        (tmp_path / "sdr.db").write_bytes(b"x" * 9000)
    replaced = settle(tmp_path, HERE, copy)
    assert (replaced is None) == missing
    assert _trust(tmp_path) == ({"Shed": "pending"}, 0, 0, 1)


@pytest.mark.parametrize("step", ["disk", "rename"])
def test_what_stops_half_way_is_done_again_at_the_next_start(tmp_path, monkeypatch, step):
    _trusting(tmp_path)
    if step == "disk":
        monkeypatch.setattr(database.audit, "add_local", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            settle(tmp_path, HERE, None)
        monkeypatch.undo()
        # All of it or nothing, and no mark that says that it was done.
        assert _trust(tmp_path) == ({"Shed": "admitted"}, 1, 1, 0)
    else:

        def stop(*_: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(Path, "replace", stop)
        with pytest.raises(StoreError, match="No space left"):
            settle(tmp_path, HERE, None)
        monkeypatch.undo()
        assert _trust(tmp_path)[0] == {"Shed": "pending"}
    assert not (tmp_path / "settled").exists()
    settle(tmp_path, HERE, None)
    assert _trust(tmp_path)[0] == {"Shed": "pending"}
    assert (tmp_path / "settled").read_text() == HERE


def test_nothing_settles_beside_a_controller_or_in_what_cannot_be_read(tmp_path):
    async def meanwhile(_):
        with pytest.raises(StoreError, match="another process"):
            settle(tmp_path, HERE, None)

    with_database(tmp_path, meanwhile)
    (tmp_path / "sdr.db").write_bytes(b"x" * 9000)
    with pytest.raises(StoreError):
        settle(tmp_path, HERE, None)
    assert not (tmp_path / "settled").exists()


def test_a_database_of_a_newer_program_is_not_touched(tmp_path):
    _trusting(tmp_path)
    with contextlib.closing(sqlite3.connect(tmp_path / "sdr.db")) as newer:
        newer.execute("PRAGMA user_version = 99")
    with pytest.raises(StoreError, match="version 99"):
        settle(tmp_path, HERE, None)
    assert not (tmp_path / "settled").exists()


@pytest.mark.parametrize("damaged", [False, True])
def test_a_log_of_the_old_database_does_not_reach_the_restored_one(tmp_path, damaged):
    """After a crash the last changes are in a file beside the database."""
    filled(tmp_path / "source")
    source = tmp_path / "source" / "sdr.db"
    crashed = tmp_path / "state"
    crashed.mkdir()
    left = sqlite3.connect(tmp_path / "live.db")
    left.execute("PRAGMA journal_mode = WAL")
    left.execute("CREATE TABLE theirs (x)")
    left.commit()
    for ending in ("", "-wal", "-shm"):
        (crashed / f"sdr.db{ending}").write_bytes((tmp_path / f"live.db{ending}").read_bytes())
    left.close()
    if damaged:
        # Then the log cannot be moved into the database first.
        (crashed / "sdr.db").write_bytes(b"no database at all" * 100)
        (crashed / "sdr.db-journal").write_bytes(b"no journal either")
    log = (crashed / "sdr.db-wal").read_bytes()
    replaced = restore(crashed, source)
    assert replaced
    assert [path.name for path in crashed.glob("sdr.db*")] == ["sdr.db"]
    assert with_database(crashed, lambda store: store.run(names)) == ["alex"]
    assert replaced.with_name(replaced.name + "-wal").read_bytes() == log
    if not damaged:
        with contextlib.closing(sqlite3.connect(replaced)) as connection:
            assert connection.execute("SELECT count(*) FROM theirs").fetchone() == (0,)


def test_whether_a_database_is_whole(tmp_path):
    """Files that were copied while a program wrote to them may not belong together."""
    folder, path = tmp_path / "state", tmp_path / "state" / "sdr.db"
    folder.mkdir()
    assert not is_sound(folder)
    path.touch()
    assert not is_sound(folder)
    path.unlink()

    async def while_it_is_open(store):
        await store.run(lambda c: add_alex(c))
        assert (folder / "sdr.db-wal").stat().st_size > 0
        return is_sound(folder)

    assert with_database(folder, while_it_is_open)
    assert is_sound(folder)
    whole = path.read_bytes()

    def after(change: Callable[[sqlite3.Connection], object]) -> bool:
        path.write_bytes(whole)
        with contextlib.closing(sqlite3.connect(path)) as connection:
            connection.execute("PRAGMA ignore_check_constraints = ON")
            change(connection)
            connection.commit()
        return is_sound(folder)

    assert after(lambda c: c.execute("PRAGMA user_version = 99"))  # of a newer program
    assert not after(lambda c: c.execute("PRAGMA application_id = 1"))
    assert not after(lambda c: c.execute("UPDATE users SET role = 'king'"))
    assert not after(lambda c: c.execute("DELETE FROM users"))  # what belonged to them stays
    path.write_bytes(whole[: 4096 * 3])
    assert not is_sound(folder)
    path.write_bytes(b"no database at all" * 1000)
    assert not is_sound(folder)
    assert [file.name for file in folder.iterdir() if "partial" in file.name] == []


def test_what_cannot_be_restored_changes_nothing(tmp_path):
    filled(tmp_path)
    before = (tmp_path / "sdr.db").read_bytes()
    foreign, newer, broken = (tmp_path / name for name in ("foreign.db", "newer.db", "broken.db"))
    with sqlite3.connect(foreign) as other:
        other.execute("CREATE TABLE theirs (x)")
    other.close()
    broken.write_bytes(before[:4096] + os.urandom(len(before) - 4096))
    with_database(tmp_path / "n", lambda store: store.run(add_alex), LATER)
    (tmp_path / "n" / "sdr.db").rename(newer)
    for path in (foreign, newer, broken, tmp_path / "missing.db"):
        with pytest.raises(StoreError):
            restore(tmp_path, path)
    assert (tmp_path / "sdr.db").read_bytes() == before
    assert with_database(tmp_path, lambda store: store.run(names)) == ["alex"]


def test_restore_into_an_empty_place(tmp_path):
    filled(tmp_path / "a")
    (tmp_path / "b").mkdir()
    assert restore(tmp_path / "b", tmp_path / "a" / "sdr.db") is None
    assert with_database(tmp_path / "b", lambda store: store.run(names)) == ["alex"]


def test_a_full_disk_leaves_no_half_backup(tmp_path, monkeypatch):
    def full(*_):
        raise OSError(28, "No space left on device")

    async def check(store):
        monkeypatch.setattr(database.os, "fsync", full)
        with pytest.raises(StoreError, match="No space"):
            await store.backup()
        monkeypatch.undo()
        assert list((tmp_path / "backups").iterdir()) == []
        assert await store.run(names) == []

    with_database(tmp_path, check)


# --- what an independent review found ---


def _crashed(folder: Path, lines: int) -> None:
    """The files that a controller leaves when it is killed: a database and its log."""
    live = folder / "live"

    async def fill(store):
        await store.run(add_alex)
        await store.run(lambda c: c.execute("PRAGMA user_version").fetchall())
        for number in range(lines):
            await store.run(lambda c, n=number: audit.add(c, at_us=n, actor="x", action="a.b"))
        for ending in ("", "-wal"):
            (folder / f"sdr.db{ending}").write_bytes((live / f"sdr.db{ending}").read_bytes())

    with_database(live, fill)


def _lines(connection: sqlite3.Connection) -> int:
    return connection.execute("SELECT count(*) FROM audit WHERE action = 'a.b'").fetchone()[0]


@pytest.mark.parametrize("step", ["copyfile", "checkpoint", "replace"])
def test_a_restore_that_stops_half_way_loses_nothing_of_the_old_database(
    tmp_path, monkeypatch, step
):
    _crashed(tmp_path, 20)
    backup = with_database(tmp_path / "live", lambda store: store.backup())

    def stop(*_: object) -> None:
        raise OSError(28, "No space left on device")

    if step == "copyfile":
        monkeypatch.setattr(database.shutil, "copyfile", stop)
    elif step == "checkpoint":
        connect = database._connect

        def small(path: Path) -> sqlite3.Connection:
            connection = connect(path)
            if path.name == "sdr.db":
                resource.setrlimit(resource.RLIMIT_FSIZE, (4096, limit[1]))
            return connection

        limit = resource.getrlimit(resource.RLIMIT_FSIZE)
        monkeypatch.setattr(database, "_connect", small)
    else:
        rename = Path.replace

        def last(self: Path, target: Path) -> Path:
            return stop() if target.name == "sdr.db" else rename(self, target)  # type: ignore

        monkeypatch.setattr(Path, "replace", last)
    try:
        with pytest.raises(StoreError):
            restore(tmp_path, backup)
    finally:
        if step == "checkpoint":
            resource.setrlimit(resource.RLIMIT_FSIZE, limit)
        monkeypatch.undo()
    assert with_database(tmp_path, lambda store: store.run(_lines)) == 20
    # And what it had begun is gone, with every journal.
    assert not list(tmp_path.glob("restoring.db*"))


def test_a_program_that_reads_the_old_database_stops_the_restore(tmp_path, monkeypatch):
    filled(tmp_path)
    backup = with_database(tmp_path, lambda store: store.backup())
    connect = database._connect

    def hasty(path: Path) -> sqlite3.Connection:
        connection = connect(path)
        connection.execute("PRAGMA busy_timeout = 1")
        return connection

    monkeypatch.setattr(database, "_connect", hasty)
    with contextlib.closing(sqlite3.connect(tmp_path / "sdr.db")) as other:
        other.execute("BEGIN")
        other.execute("SELECT count(*) FROM users").fetchone()
        with contextlib.closing(sqlite3.connect(tmp_path / "sdr.db")) as writer:
            writer.execute("UPDATE users SET name = 'olga'")
            writer.commit()
            with pytest.raises(StoreError, match="another program"):
                restore(tmp_path, backup)
    assert with_database(tmp_path, lambda store: store.run(names)) == ["olga"]


def test_what_a_killed_program_left_behind_is_removed(tmp_path):
    """A journal beside a file with an old name would be read into the new file."""
    filled(tmp_path)
    backup = with_database(tmp_path, lambda store: store.backup())
    left = [
        tmp_path / "restoring.db",
        tmp_path / "restoring.db-journal",
        tmp_path / "restoring.db.partial",
        backup.with_name("manual-x.db.partial"),
        backup.with_name("manual-x.db.partial-journal"),
    ]
    for path in left:
        path.write_bytes(b"x")
    with_database(tmp_path, lambda store: store.run(names))
    assert not [path for path in left if path.exists()]
    for path in left[:3]:
        path.write_bytes(b"x")
    restore(tmp_path, backup)
    assert not [path for path in left if path.exists()]
    assert backup.exists()


def test_a_restore_as_root_leaves_files_of_the_owner_of_the_folder(tmp_path, monkeypatch):
    filled(tmp_path / "source")
    filled(tmp_path / "state")
    given: dict[str, tuple[int, int]] = {}
    real = os.stat(tmp_path)

    def give(path: Path, user: int, group: int) -> None:
        given[path.name] = (user, group)

    monkeypatch.setattr(database.os, "geteuid", lambda: 0)
    monkeypatch.setattr(database.os, "chown", give)
    replaced = restore(tmp_path / "state", tmp_path / "source" / "sdr.db")
    assert replaced
    names_given = {"sdr.lock", "restoring.db.partial", replaced.name}
    assert given == dict.fromkeys(names_given, (real.st_uid, real.st_gid))
    with pytest.raises(StoreError, match="make it for the user of the controller"):
        restore(tmp_path / "none", tmp_path / "source" / "sdr.db")
    assert not (tmp_path / "none").exists()


@pytest.mark.skipif(os.getuid() != 0, reason="only root can become another user")
def test_the_controllers_user_can_open_what_root_has_restored(tmp_path):
    filled(tmp_path / "source")
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    os.chown(state, 7102, 7102)
    restore(state, tmp_path / "source" / "sdr.db")
    assert {(p.stat().st_uid, p.stat().st_gid) for p in state.iterdir()} == {(7102, 7102)}


def test_a_folder_that_cannot_be_used_is_no_crash(tmp_path):
    filled(tmp_path)
    (tmp_path / "file").touch()
    with pytest.raises(StoreError):
        restore(tmp_path / "file" / "state", tmp_path / "sdr.db")


def test_the_new_backup_stays_when_the_clock_is_behind(tmp_path):
    filled(tmp_path)
    folder = tmp_path / "backups"
    folder.mkdir()
    for number in range(3):
        path = folder / f"before-v{NEXT}-{number}.db"
        path.touch()
        os.utime(path, (2**33, 2**33 + number))
    with_database(tmp_path, lambda store: store.run(names), LATER)
    kept = sorted(path.name for path in folder.iterdir())
    assert len(kept) == 3
    (new,) = (name for name in kept if name not in {f"before-v{NEXT}-{n}.db" for n in range(3)})
    assert restore(tmp_path, folder / new)


def test_a_migration_that_fails_again_and_again_keeps_the_older_backups(tmp_path):
    filled(tmp_path)
    with_database(tmp_path, lambda store: store.run(names), LATER)
    (first,) = (tmp_path / "backups").iterdir()
    broken = (*LATER, "CREATE TABLE extra (x INTEGER) STRICT;\n")
    for _ in range(5):
        with pytest.raises(StoreError):
            with_database(tmp_path, lambda store: store.run(names), broken)
    left = sorted(path.name for path in (tmp_path / "backups").iterdir())
    assert first.name in left
    assert len([name for name in left if name.startswith(f"before-v{NEXT + 1}-")]) == 3


def test_a_table_can_be_built_anew_without_losing_what_points_to_it(tmp_path):
    filled(tmp_path)
    columns = "CREATE TABLE fresh AS SELECT * FROM users;\nDROP TABLE users;\n"
    with sqlite3.connect(tmp_path / "sdr.db") as connection:
        (made,) = connection.execute(
            "SELECT sql FROM sqlite_schema WHERE name = 'users'"
        ).fetchone()
    connection.close()
    script = f"{columns}{made};\nINSERT INTO users SELECT * FROM fresh;\nDROP TABLE fresh;\n"

    def left(connection):
        (count,) = connection.execute("SELECT count(*) FROM sign_ins").fetchone()
        return count, connection.execute("PRAGMA foreign_keys").fetchone()[0]

    assert with_database(tmp_path, lambda s: s.run(left), (*MIGRATIONS, script)) == (1, 1)


def test_a_migration_that_is_killed_leaves_the_version_before(tmp_path):
    filled(tmp_path)
    program = """
import asyncio, sys
from pathlib import Path
from cookie_jar_sdr.store import Database
from cookie_jar_sdr.store.migrate import MIGRATIONS
endless = '''CREATE TABLE extra (x INTEGER) STRICT;
INSERT INTO extra WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n
WHERE x < 1000000000) SELECT x FROM n;
'''
asyncio.run(Database(Path(sys.argv[1]), (*MIGRATIONS, endless)).open())
"""
    process = subprocess.Popen(
        [sys.executable, "-c", program, str(tmp_path)],
        env={**os.environ, "PYTHONPATH": str(Path(database.__file__).parents[2])},
    )
    try:
        end = time.monotonic() + 20
        # Until pages of the half migration are on the disk.
        while not ((log := tmp_path / "sdr.db-wal").exists() and log.stat().st_size > 2**20):
            assert time.monotonic() < end
            assert process.poll() is None
            time.sleep(0.01)
    finally:
        process.kill()
        process.wait()

    def state(connection):
        tables = connection.execute("SELECT count(*) FROM sqlite_schema WHERE name = 'extra'")
        return tables.fetchone()[0], names(connection)

    assert with_database(tmp_path, lambda store: store.run(state)) == (0, ["alex"])


def test_a_clock_that_was_ahead_shuts_nobody_out(tmp_path):
    def many(connection):
        user_id = add_alex(connection)
        for number in range(6):
            accounts.add_sign_in(
                connection,
                f"sn_7ZZZZZZZZZZZZZZZZZZZZZZZZ{number}",
                user_id,
                bytes([number]) * 32,
                now_us=2**60 + number,
                expires_us=2**61,
                most=5,
            )
        fresh = new_id(IdKind.SIGN_IN)
        accounts.add_sign_in(
            connection, fresh, user_id, b"f" * 32, now_us=now_us(), expires_us=2**61, most=5
        )
        return fresh, [row[0] for row in connection.execute("SELECT sign_in_id FROM sign_ins")]

    fresh, left = with_database(tmp_path, lambda store: store.run(many))
    assert fresh in left
    assert len(left) == 5


def test_whether_the_disk_can_be_written_is_looked_up_after_a_failure(tmp_path):
    async def check(store):
        await store.check()
        with full_disk():
            with pytest.raises(StoreError):
                for number in range(100):
                    await store.run(
                        lambda c, n=number: audit.add(c, at_us=n, actor="x", action="a.b")
                    )
            with pytest.raises(StoreError):
                await store.check()
            assert await store.run(names) == []  # reading goes on
        await store.check()
        assert not store._failing

    with_database(tmp_path, check)


# --- the history, a file of its own ---


def with_history(folder: Path, work: Callable):
    async def whole():
        store = History(folder)
        await store.open()
        try:
            return await work(store)
        finally:
            await store.close()

    return asyncio.run(whole())


def signal() -> SignalEvent:
    moment = now()
    return SignalEvent(
        event_id=new_id(IdKind.EVENT),
        device_id=new_id(IdKind.DEVICE),
        started_at=moment,
        last_heard_at=moment,
        heard_s=0,
        frequency_hz=1,
        bandwidth_hz=1,
        peak_dbfs=-30,
        mean_dbfs=-30,
        noise_dbfs=-60,
    )


def heard(connection: sqlite3.Connection) -> list[SignalEvent]:
    return signals.page(connection, EventQuery())


def test_the_history_is_beside_the_database_and_in_no_backup(tmp_path):
    filled(tmp_path)
    one = signal()

    async def work(store):
        await store.run(lambda connection: signals.save(connection, [one]))
        with pytest.raises(StoreError, match="no backup"):
            await store.backup()
        return await store.run(lambda c: [c.execute(f"PRAGMA {n}").fetchone()[0] for n in wanted])

    wanted = ("journal_mode", "synchronous", "foreign_keys", "secure_delete")
    assert with_history(tmp_path, work) == ["wal", 1, 1, 1]
    assert stat.S_IMODE((tmp_path / "history.db").stat().st_mode) == 0o600
    made = with_database(tmp_path, lambda store: store.backup())
    assert one.event_id.encode() not in made.read_bytes()
    assert one.event_id.encode() in (tmp_path / "history.db").read_bytes()
    # Nor does putting a backup in place change it.
    restore(tmp_path, made)
    assert with_history(tmp_path, lambda store: store.run(heard)) == [one]


def test_both_files_are_open_at_once_and_each_only_once(tmp_path):
    async def both():
        ours, history = Database(tmp_path), History(tmp_path)
        await ours.open()
        await history.open()
        for again in (Database(tmp_path), History(tmp_path)):
            with pytest.raises(StoreError, match="another process"):
                await again.open()
            await again.close()
        await ours.close()
        await history.close()

    asyncio.run(both())


def test_no_file_takes_the_place_of_the_other(tmp_path):
    filled(tmp_path)
    with_history(tmp_path, lambda store: store.run(heard))
    ours, history = tmp_path / "sdr.db", tmp_path / "history.db"
    ours.rename(tmp_path / "x")
    history.rename(ours)
    (tmp_path / "x").rename(history)
    with pytest.raises(StoreError, match=r"history\.db: .*not this one"):
        with_history(tmp_path, lambda store: store.run(heard))
    with pytest.raises(StoreError, match=r"sdr\.db: .*not this one"):
        with_database(tmp_path, lambda store: store.run(names))


def test_a_history_that_cannot_be_read_can_be_moved_away(tmp_path):
    path = tmp_path / "history.db"
    path.write_bytes(b"no database at all" * 100)
    with pytest.raises(StoreError, match=r"history\.db: DatabaseError"):
        with_history(tmp_path, lambda store: store.run(heard))
    path.rename(tmp_path / "old")
    assert with_history(tmp_path, lambda store: store.run(heard)) == []
    with contextlib.closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA user_version = 99")
        connection.commit()
    with pytest.raises(StoreError, match=r"history\.db: .*has version 99"):
        with_history(tmp_path, lambda store: store.run(heard))
