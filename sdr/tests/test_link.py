"""The sockets between the services: who gets in, and what a broken end does."""

from __future__ import annotations

import asyncio
import os
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from bench import platform, run

from cookie_jar_sdr import interface
from cookie_jar_sdr.contracts import ContractError
from cookie_jar_sdr.link import (
    Answer,
    Call,
    CallClient,
    Caller,
    NewAdministrator,
    Problem,
    Service,
    UnixListener,
    caller_uid,
    expected_uid,
)
from cookie_jar_sdr.link.calls import Status, result_of


@pytest.fixture
def folder():
    # Short, because the path of a Unix socket has 107 characters at most.
    with tempfile.TemporaryDirectory(prefix="sdr-") as name:
        yield Path(name)


def test_the_kernel_names_the_caller():
    ours, theirs = socket.socketpair(socket.AF_UNIX)
    with ours, theirs:
        assert caller_uid(ours) == os.getuid()


def test_each_service_expects_the_user_of_the_other(monkeypatch):
    monkeypatch.setattr(os, "getuid", lambda: int(Service.CONTROLLER))
    assert expected_uid(Service.API, listener=Service.CONTROLLER) == Service.API
    # In a checkout all run as one user, and only that one is let in.
    monkeypatch.setattr(os, "getuid", lambda: 1000)
    assert expected_uid(Service.API, listener=Service.CONTROLLER) == 1000
    assert len({int(service) for service in Service}) == len(Service)


def test_a_socket_is_never_open_to_everybody(folder, monkeypatch):
    modes = []
    bind = socket.socket.bind

    class Watched(socket.socket):
        def bind(self, address):
            bind(self, address)
            modes.append(stat.S_IMODE(os.stat(address).st_mode))

    monkeypatch.setattr(socket, "socket", Watched)
    before = os.umask(0)
    try:
        for name, mode in (("a", 0o660), ("b", 0o600)):
            UnixListener(folder / name, mode=mode).open().close()
        assert os.umask(0) == 0
    finally:
        os.umask(before)
    assert modes == [0o660, 0o600]


def test_a_socket_that_a_killed_process_left_is_replaced(folder):
    path = folder / "a.sock"
    UnixListener(path).open().close()
    assert path.exists()
    with UnixListener(path).open() as listener, socket.socket(socket.AF_UNIX) as client:
        client.connect(str(path))
        with pytest.raises(FileExistsError, match="another process"):
            UnixListener(path).open()
        assert listener.fileno() > 0


def test_a_file_that_is_no_socket_is_left_alone(folder):
    path = folder / "a.sock"
    path.write_text("important")
    with pytest.raises(FileExistsError, match="not a socket"):
        UnixListener(path).open()
    assert path.read_text() == "important"


def test_a_user_that_is_not_expected_is_refused():
    async def check() -> None:
        async with platform() as p:
            path = p.paths.run / "other.sock"
            await p.controller._listen(path, {os.getuid() + 1}, p.controller._for_sdrctl)
            async with CallClient(path) as client:
                got = await client.call(Call(operation="local.status"))
                assert got.problem and got.problem.code == "unavailable"

    run(check())


@pytest.mark.skipif(os.getuid() != 0, reason="only root can become somebody else")
def test_another_user_of_the_machine_is_refused_by_the_kernel():
    program = """
import os, socket, sys
os.setgroups([]); os.setgid(65534); os.setuid(65534)
client = socket.socket(socket.AF_UNIX)
try:
    client.connect(sys.argv[1])
except PermissionError:
    sys.exit(7)
"""

    async def check() -> None:
        async with platform() as p:
            p.paths.run.parent.chmod(0o755)
            for path in (p.paths.controller_socket, p.paths.local_socket):
                other = await asyncio.create_subprocess_exec(
                    sys.executable, "-c", program, str(path), stderr=subprocess.PIPE
                )
                assert await other.wait() == 7

    run(check())


def test_what_is_no_call_is_refused():
    async def check() -> None:
        async with platform() as p:
            session = p.link._session
            assert session
            for body in (
                b"",
                b"{",
                b'{"operation": 1}',
                b'{"operation":"x","caller":{"address":"\\n"}}',
            ):
                async with session.post("http://controller/call", data=body) as got:
                    assert b'"bad_record"' in await got.read()

    run(check())


@pytest.mark.parametrize(
    "reply",
    [b"", b"garbage", b"HTTP/1.1 500 X\r\nContent-Length: 0\r\n\r\n", b"HTTP/1.1 200 OK\r\n\r\n{"],
)
def test_a_controller_that_answers_nonsense(folder, reply):
    async def check() -> None:
        async def answer(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(reply)
            await writer.drain()
            writer.close()

        server = await asyncio.start_unix_server(answer, folder / "a.sock")
        async with CallClient(folder / "a.sock") as client:
            got = await client.call(Call(operation="health.read"))
            assert got.problem and got.problem.code in ("unavailable", "bad_record")
        server.close()
        await server.wait_closed()

    asyncio.run(check())


def test_a_client_that_was_not_opened(folder):
    with pytest.raises(RuntimeError):
        asyncio.run(CallClient(folder / "a.sock").call(Call(operation="health.read")))


def test_a_problem_becomes_an_error_again():
    with pytest.raises(ContractError) as refused:
        result_of(Answer(problem=Problem(code="too_many_attempts", wait_s=9)), Status)
    assert (refused.value.code, refused.value.wait_s) == ("too_many_attempts", 9)


@pytest.mark.parametrize(
    "record",
    [
        Caller(secret="hidden"),
        Call(operation="x", caller=Caller(secret="hidden"), body={"password": "hidden"}),
        Answer(secret="hidden", result={"secret": "hidden"}),
        NewAdministrator(name="alex", password="hidden"),
        interface.SignIn(name="alex", password="hidden"),
        interface.PasswordProof(password="hidden"),
        interface.PasswordChange(current="hidden", new="hidden"),
        interface.AccountRequest(name="alex", password="hidden"),
        interface.AccountChange(password="hidden"),
    ],
)
def test_what_holds_a_secret_does_not_show_it_in_a_log(record):
    assert repr(record) == f"{type(record).__name__}(...)"
