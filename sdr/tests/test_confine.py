"""What a service gives up before it begins: every kind of socket that it has no use for.

The filter stays for as long as a process runs, so each test has a process of its own.
"""

from __future__ import annotations

import platform
import struct
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from cookie_jar_sdr import confine

ROOT = Path(__file__).resolve().parents[1]
PREAMBLE = """
import asyncio, ctypes, errno, os, socket, subprocess, sys, threading
from cookie_jar_sdr.confine import only_sockets


def refused(what):
    try:
        what()
    except OSError as err:
        return errno.errorcode[err.errno]
    return "allowed"


def can_open(family, kind=socket.SOCK_STREAM):
    return refused(lambda: socket.socket(family, kind).close()) != "EACCES"
"""


def alone(body: str) -> list[str]:
    """What this prints in a process of its own."""
    done = subprocess.run(
        [sys.executable, "-c", PREAMBLE + textwrap.dedent(body)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


#: An emulated machine takes the filter and does nothing with it.
needs_filters = pytest.mark.skipif(
    alone("print(only_sockets(socket.AF_UNIX))") != ["True"],
    reason="needs seccomp filters, which an emulated CPU has not",
)


@needs_filters
def test_only_the_named_kinds_can_be_opened():
    said = alone("""
        assert can_open(socket.AF_INET) and can_open(socket.AF_NETLINK, socket.SOCK_RAW)
        assert only_sockets(socket.AF_UNIX, socket.AF_NETLINK)
        for name in ("AF_UNIX", "AF_NETLINK", "AF_INET", "AF_INET6", "AF_ALG", "AF_VSOCK"):
            print(name, can_open(getattr(socket, name), socket.SOCK_RAW))
        one, other = socket.socketpair()
        one.sendall(b"a pair"); print(other.recv(9).decode())
        # The kernel uses the lower half of the number only, and so does the filter.
        libc = ctypes.CDLL(None, use_errno=True)
        libc.socket.argtypes = [ctypes.c_long] * 3
        print(libc.socket((1 << 32) + socket.AF_INET, 1, 0), errno.errorcode[ctypes.get_errno()])
    """)
    assert said == [
        *("AF_UNIX True", "AF_NETLINK True", "AF_INET False", "AF_INET6 False"),
        *("AF_ALG False", "AF_VSOCK False", "a pair", "-1 EACCES"),
    ]


@needs_filters
def test_it_holds_for_other_threads_and_for_the_programs_that_are_started():
    said = alone("""
        go, results = threading.Event(), []
        def work():
            go.wait()
            results.append(can_open(socket.AF_INET))
        before = threading.Thread(target=work); before.start()
        assert only_sockets(socket.AF_UNIX)
        go.set(); before.join()
        print(results)
        text = "import socket; socket.socket(socket.AF_INET)"
        ended = subprocess.run([sys.executable, "-c", text], capture_output=True, text=True)
        print(ended.stderr.splitlines()[-1])
    """)
    assert said == ["[False]", "PermissionError: [Errno 13] Permission denied"]


@needs_filters
def test_a_second_filter_takes_more_away_and_gives_nothing_back():
    said = alone("""
        assert only_sockets(socket.AF_UNIX)
        assert only_sockets(socket.AF_UNIX, socket.AF_INET)
        print(can_open(socket.AF_UNIX), can_open(socket.AF_INET))
    """)
    assert said == ["True False"]


@needs_filters
def test_io_uring_which_opens_sockets_by_itself_is_refused():
    said = alone("""
        assert only_sockets(socket.AF_UNIX)
        libc = ctypes.CDLL(None, use_errno=True)
        room = ctypes.create_string_buffer(120)
        print(libc.syscall(425, 1, room), errno.errorcode[ctypes.get_errno()])
    """)
    assert said == ["-1 EACCES"]


def test_another_machine_is_told_apart(monkeypatch):
    monkeypatch.setattr(platform, "machine", lambda: "riscv64")
    assert confine.only_sockets(1) is False


# --- the filter itself, run here ---


def answer(code: bytes, *, audit: int, number: int, first: int) -> int:
    """What the kernel would do with this filter for one system call."""
    data = struct.pack("=IIQ", number, audit, 0) + struct.pack("=Q", first)
    steps = [struct.unpack_from("=HBBI", code, at) for at in range(0, len(code), 8)]
    at, held = 0, 0
    while True:
        kind, yes, no, value = steps[at]
        at += 1
        if kind == 0x20:
            held = struct.unpack_from("=I", data, value)[0]
        elif kind == 0x06:
            return value
        else:
            at += yes if (held == value if kind == 0x15 else held >= value) else no


ALLOWED, REFUSED = 0x7FFF0000, 0x0005000D


@pytest.mark.parametrize("name", sorted(confine._MACHINES))
@pytest.mark.parametrize("families", [(), (1,), (1, 2, 10), (16, 1, 1)])
def test_each_step_of_the_filter_on_both_machines(name, families):
    machine = confine._MACHINES[name]
    code = confine.program(machine, families)

    def of(number: int, first: int = 0, audit: int = machine["audit"]) -> int:
        return answer(code, audit=audit, number=number, first=first)

    for call in ("socket", "socketpair"):
        for family in range(50):
            expected = ALLOWED if family in families else REFUSED
            assert of(machine[call], family) == expected, (call, family)
            assert of(machine[call], family | 7 << 32) == expected
    for other in {0, 1, 41, 42, 53, 198, 199, 424, 426} - {
        machine["socket"],
        machine["socketpair"],
    }:
        assert of(other, 2) == ALLOWED, other
    assert of(425) == REFUSED
    assert of(0x40000000) == of(0x40000000 + machine["socket"], 1) == REFUSED
    assert of(0, audit=0x40000003) == of(machine["socket"], 1, audit=0x40000003) == REFUSED
