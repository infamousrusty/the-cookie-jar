"""What runs on the machine itself: ``sdrctl``, housekeeping, start and stop.

``test_processes.py`` starts the same programs as processes of their own.
"""

from __future__ import annotations

import asyncio
import io
import os
import signal
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

import aiohttp
import pytest
from bench import PASSWORD, ROOT, Certificates, Front, platform, run

from cookie_jar_sdr import sdrctl
from cookie_jar_sdr.agent import service as agent_service
from cookie_jar_sdr.api import service as api_service
from cookie_jar_sdr.contracts import IdKind, new_id
from cookie_jar_sdr.controller import desk as desks
from cookie_jar_sdr.controller import service
from cookie_jar_sdr.controller.service import Controller, tidy
from cookie_jar_sdr.dsp import service as dsp_service
from cookie_jar_sdr.link.joining import Invitation, as_text, from_text
from cookie_jar_sdr.runtime import ConfigError, Paths
from cookie_jar_sdr.store import StoreError, accounts, audit
from cookie_jar_sdr.store.times import DAY, HOUR, now_us


async def _sdrctl(paths: Paths, capsys, monkeypatch, *arguments: str, text: str = ""):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    environment = {"SDR_STATE_DIR": str(paths.state), "SDR_RUN_DIR": str(paths.run)}
    code = await asyncio.to_thread(sdrctl.main, list(arguments), environment)
    said = capsys.readouterr()
    return code, said.out, said.err


def test_each_command_of_the_machine(capsys, monkeypatch):
    async def check() -> None:
        async with platform() as p:

            async def ask(*arguments: str, text: str = ""):
                return await _sdrctl(p.paths, capsys, monkeypatch, *arguments, text=text)

            code, said, _ = await ask("status")
            assert code == 0
            assert "0 account(s), 0 administrator(s)" in said

            code, said, wrong = await ask("administrator", "alex", text="short\n")
            assert (code, said) == (1, "")
            assert "too short" in wrong
            code, said, wrong = await ask("administrator", "Alex", text=PASSWORD)
            assert (code, said) == (1, "")
            assert PASSWORD not in wrong
            code, said, wrong = await ask("administrator", "alex", text=PASSWORD + "\n")
            assert (code, wrong) == (0, "")
            assert PASSWORD not in said
            assert "1 account(s), 1 administrator(s)" in (await ask("status"))[1]

            code, said, _ = await ask("backup")
            assert code == 0
            made = Path(said.strip())
            assert made.parent == p.paths.state / "backups"

            code, said, wrong = await ask("restore", str(made))
            assert (code, said) == (1, "")
            assert "another process has the database open" in wrong

            code, said, _ = await ask("backup", "--keep", "1")
            assert code == 0
            assert list(made.parent.iterdir()) == [Path(said.strip())]
            made = Path(said.strip())
            code, said, wrong = await ask("backup", "--keep", "101")
            assert (code, said) == (1, "")
            assert list(made.parent.iterdir()) == [made]

            log = await p.log(await p.sign_in("alex"))
            assert [(e["action"], e["actor"], e["outcome"]) for e in log] == [
                ("account.sign_in", log[0]["actor"], "done"),
                ("local.backup", "sdrctl", "done"),
                ("local.backup", "sdrctl", "done"),
                ("local.administrator", "sdrctl", "done"),
            ]
            assert log[1]["object_id"] == made.name

            await p.controller.stop()
            code, said, wrong = await ask("settle", "--mark", "../x")
            assert (code, said) == (1, "")
            assert "a mark is 32 digits" in wrong
            code, said, _ = await ask("settle", "--mark", "0" * 32, "--copy", str(made))
            assert (code, said) == (0, "")
            assert (p.paths.state / "settled").read_text() == "0" * 32
            assert not list(p.paths.state.glob("replaced-*"))
            (p.paths.state / "sdr.db").write_bytes(b"x" * 9000)
            code, said, _ = await ask("settle", "--mark", "0" * 32, "--copy", str(made))
            assert code == 0
            assert "the database was damaged and lies at" in said
            code, said, _ = await ask("restore", str(made))
            assert code == 0
            assert "everybody has to sign in again" in said
            assert "the database that was there before" in said
            code, _, wrong = await ask("status")
            assert (code, wrong) == (1, "sdrctl: The service is not ready.\n")

    run(check())


def test_a_wrong_folder_is_named(capsys):
    assert sdrctl.main(["status"], {"SDR_RUN_DIR": "relative"}) == 1
    assert "not an absolute path: relative" in capsys.readouterr().err


def test_housekeeping_deletes_what_has_run_out_and_nothing_else(caplog):
    caplog.set_level("INFO")

    def fill(connection: sqlite3.Connection) -> None:
        at_us = now_us()
        user = accounts.users(connection)[0].user_id
        connection.execute("DELETE FROM sign_ins")
        connection.execute("DELETE FROM audit")
        for name, used_us, expires_us in (
            ("fresh", at_us, at_us + DAY),
            ("expired", at_us, at_us - 1),
            ("idle", at_us - 24 * HOUR - 1, at_us + DAY),
            ("nearly idle", at_us - 23 * HOUR, at_us + DAY),
        ):
            connection.execute(
                "INSERT INTO sign_ins VALUES (?, ?, ?, ?, ?, ?, ?)",
                (name, user, name.ljust(32).encode(), used_us, used_us, expires_us, used_us),
            )
        for name, age in (("old", 366), ("young", 364)):
            audit.add(connection, at_us=at_us - age * DAY, actor="x", action="a.b", object_id=name)

    def left(connection: sqlite3.Connection) -> tuple[list[str], list[str]]:
        rows = connection.execute("SELECT sign_in_id FROM sign_ins ORDER BY 1").fetchall()
        return [row[0] for row in rows], [e.object_id for e in audit.page(connection, None, 9)]

    async def check() -> None:
        async with platform() as p:
            await p.administrator()
            database = p.controller._database
            await database.run(fill)
            await database.run(tidy)
            assert await database.run(left) == (["fresh", "nearly idle"], ["young"])
            await database.run(tidy)

    run(check())
    assert caplog.text.count("1 lines of the audit log were older than 365 days") == 1


def test_housekeeping_goes_on_after_a_failure(monkeypatch, caplog):
    async def check() -> None:
        async with platform() as p:
            tries = 0
            again = asyncio.Event()

            async def failing(_: object) -> None:
                nonlocal tries
                tries += 1
                if tries == 3:
                    again.set()
                    await asyncio.sleep(60)
                raise StoreError("disk full")

            monkeypatch.setattr(service, "_HOUSEKEEPING_S", 0.0)
            monkeypatch.setattr(p.controller._database, "run", failing)
            chores = asyncio.create_task(p.controller._housekeeping())
            await again.wait()
            chores.cancel()
            await asyncio.gather(chores, return_exceptions=True)

    run(check())
    assert "housekeeping failed" in caplog.text


def test_a_start_that_fails_closes_what_was_open(monkeypatch):
    async def check() -> None:
        async with platform() as p:
            await p.controller.stop()
            monkeypatch.setattr(p.paths.__class__, "local_socket", Path("/nowhere/sdrctl.sock"))
            with pytest.raises(OSError):
                await Controller(p.paths).start()
            monkeypatch.undo()
            # Neither the lock of the database nor the first socket is left.
            fresh = Controller(p.paths)
            await fresh.start()
            await fresh.stop()

    run(check())


@pytest.fixture
def environment():
    with tempfile.TemporaryDirectory(prefix="sdr-") as name:
        for folder in ("controller", "local", "api", "node", "agent", "scanner"):
            (Path(name) / "run" / folder).mkdir(parents=True)
        yield {
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT),
            "SDR_STATE_DIR": f"{name}/state",
            "SDR_RUN_DIR": f"{name}/run",
        }


async def _until(condition) -> None:
    while not condition():
        await asyncio.sleep(0.01)


def test_the_controller_runs_until_it_is_told_to_stop(environment, caplog):
    caplog.set_level("INFO")

    async def check() -> None:
        paths = Paths.read(environment)
        task = asyncio.create_task(service.serve(environment))
        # Not when its socket is there: the signal would end the tests themselves.
        await _until(lambda: "ready, with 0 account(s)" in caplog.messages)
        # For the user of the controller alone, and for the one group that may call.
        assert stat.S_IMODE(paths.local_socket.stat().st_mode) == 0o600
        assert stat.S_IMODE(paths.controller_socket.stat().st_mode) == 0o660
        os.kill(os.getpid(), signal.SIGTERM)
        await task
        # It let go of the database.
        fresh = Controller(paths)
        await fresh.start()
        await fresh.stop()

    run(check())


@pytest.mark.parametrize("port", [None, "127.0.0.1:0"])
def test_the_api_runs_until_it_is_told_to_stop(environment, port, caplog):
    caplog.set_level("INFO")

    async def check() -> None:
        paths = Paths.read(environment)
        controller = Controller(paths)
        await controller.start()
        caplog.clear()
        if port:
            environment["SDR_API_LISTEN"] = port
        task = asyncio.create_task(api_service.serve(environment))
        await _until(lambda: "ready" in caplog.messages)
        assert paths.api_socket.exists() is (port is None)
        if port is None:
            connector = aiohttp.UnixConnector(str(paths.api_socket))
            async with (
                aiohttp.ClientSession(connector=connector) as http,
                http.get("http://console.example/api/v1/health") as got,
            ):
                assert (got.status, await got.json()) == (200, {"status": "ok"})
                assert got.headers["Server"] == "sdr"
        os.kill(os.getpid(), signal.SIGTERM)
        await task
        await controller.stop()

    run(check())


@pytest.mark.parametrize(
    ("serve", "settings"),
    [
        (agent_service.serve, {"SDR_DRIVERS": "simulated"}),
        (dsp_service.serve, {"SDR_AGENTS": "agent, agent-net"}),
    ],
)
def test_agent_and_dsp_run_until_they_are_told_to_stop(environment, serve, settings, caplog):
    """Also when nobody else is there."""
    caplog.set_level("INFO")

    async def check() -> None:
        task = asyncio.create_task(serve({**environment, "SDR_SIMULATED": "/nowhere", **settings}))
        await _until(lambda: "ready" in caplog.messages)
        await asyncio.sleep(0.1)
        os.kill(os.getpid(), signal.SIGTERM)
        await task

    run(check())


@pytest.mark.parametrize(
    ("serve", "settings", "said"),
    [
        (agent_service.serve, {"SDR_AGENT": "other"}, "SDR_AGENT is"),
        (agent_service.serve, {}, "SDR_DRIVERS: choose from"),
        (dsp_service.serve, {"SDR_AGENTS": ""}, "SDR_AGENTS: choose from"),
    ],
)
def test_agent_and_dsp_name_a_wrong_setting(environment, serve, settings, said):
    with pytest.raises(ConfigError, match=said):
        run(serve({**environment, **settings}))


def test_a_failure_in_dsp_is_not_a_stop(environment, monkeypatch):
    async def broken(*_: object) -> None:
        raise RuntimeError("a mistake")

    monkeypatch.setattr(dsp_service, "relay", broken)
    with pytest.raises(RuntimeError, match="a mistake"):
        run(dsp_service.serve(environment))


def test_what_can_go_wrong_when_a_machine_joins(capsys, monkeypatch, tmp_path):
    """Each time before the code is used up, or it says that it is."""

    async def check() -> None:
        ours = Certificates(tmp_path / "ours")
        async with platform(ours.authority) as p, Front(p.address, ours) as front:
            admin = await p.administrator()
            file = tmp_path / "node.json"

            async def join(text: str, to: Path = file) -> tuple[int, str, str]:
                arguments = ("join", "--file", str(to))
                return await _sdrctl(p.paths, capsys, monkeypatch, *arguments, text=text)

            wish = {"name": "Shed", "url": front.url}
            made = await p.ask("enrolments.create", wish, cookie=admin)
            text = made.data["text"]
            for wrong, to, said in (
                ("nonsense", file, "this is not the text of an invitation"),
                (text, tmp_path / "none" / "node.json", "no file can be written in"),
                (text, Path(__file__), "this machine has joined already"),
            ):
                code, out, err = await join(wrong, to)
                assert (code, out) == (1, ""), wrong
                assert said in err
            assert front.heard == []

            code, out, err = await join(text)
            assert (code, err) == (0, "")
            assert "joined as n_" in out
            file.unlink()
            assert "wrong, used or too old" in (await join(text))[2]

            nobody = from_text(text)
            gone = Invitation(url="https://localhost:1", authority=nobody.authority, code="x")
            code, _, err = await join(as_text(gone))
            assert (code, err) == (
                os.EX_TEMPFAIL,
                "sdrctl: the platform cannot be reached: there is no connection\n",
            )
            assert not file.exists()

            # Which server that is can be read without asking anybody.
            for url, address in (
                (front.url, front.url.removeprefix("https://").replace(":", " ")),
                ("https://radio.example", "radio.example 443"),
                ("https://[2001:db8::7]:8444", "2001:db8::7 8444"),
            ):
                known = Invitation(url=url, code="a-secret")
                asked = await _sdrctl(
                    p.paths, capsys, monkeypatch, "invitation", text=as_text(known)
                )
                assert asked == (0, address + "\n", "")
            code, out, err = await _sdrctl(
                p.paths, capsys, monkeypatch, "invitation", text="nonsense"
            )
            assert (code, out) == (1, "")

    run(check())


def test_a_handler_that_breaks_is_told_without_its_reason(caplog):
    async def check() -> None:
        async with platform() as p:

            async def broken(*_: object) -> None:
                raise RuntimeError("the reason")

            p.controller.desk._handlers["health.read"] = broken  # type: ignore[assignment]
            got = await p.raw("GET", "/health")
            assert (got.status, got.data["error"]) == (
                500,
                {"code": "internal_error", "detail": ""},
            )

    run(check())
    assert "the reason" in caplog.text


def test_a_refusal_that_cannot_be_written_down_is_still_a_refusal(monkeypatch, caplog):
    async def check() -> None:
        async with platform() as p:
            await p.administrator()

            def full(*_: object, **__: object) -> None:
                raise sqlite3.OperationalError("database or disk is full")

            monkeypatch.setattr(desks.audit, "add", full)
            got = await p.ask("account.sign_in", {"name": "alex", "password": "wrong"})
            assert got.code == "sign_in_failed"
            # And a change that cannot be written down does not happen.
            got = await p.ask("account.sign_in", {"name": "alex", "password": PASSWORD})
            assert got.code == "unavailable"
            assert got.cookie is None
            count = "SELECT count(*) FROM sign_ins"
            rows = await p.controller._database.run(lambda c: c.execute(count).fetchone()[0])
            assert rows == 1  # the one that administrator() made

    run(check())
    assert "a refusal could not be written down" in caplog.text


def test_the_refusals_that_are_remembered_have_a_limit(monkeypatch):
    async def check() -> None:
        async with platform() as p:
            monkeypatch.setattr(desks, "_NOTES_REMEMBERED", 2)
            for name in ("users.list", "tokens.list", "settings.read", "audit.list"):
                assert (await p.ask(name)).code == "not_signed_in"
            admin = await p.administrator()
            guest = await p.person(admin, new_id(IdKind.USER)[-8:].lower(), "viewer")
            for name in ("users.list", "tokens.list", "settings.read", "audit.list"):
                assert (await p.ask(name, cookie=guest)).code == "not_allowed"
            assert len(p.controller.desk._noted) == 2

    run(check())
