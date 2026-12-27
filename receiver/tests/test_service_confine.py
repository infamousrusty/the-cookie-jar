"""What the receiver gives up before its port opens: every socket but those to the network.

The filter stays for as long as a process runs, so each test has a process of its own.
"""

from __future__ import annotations

import errno
import platform
import socket
import struct
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from service_helpers import kernel_filters_system_calls

from wardrive_receiver.service import confine

RECEIVER_ROOT = Path(__file__).resolve().parents[1]

built_for = pytest.mark.skipif(
    not kernel_filters_system_calls(),
    reason="needs seccomp filters, which an emulated CPU has not",
)

PREAMBLE = """
import ctypes, errno, os, socket, subprocess, sys, tempfile, threading
from wardrive_receiver.service.confine import network_sockets_only


def refused(what):
    try:
        what()
    except OSError as err:
        return errno.errorcode[err.errno]
    return "allowed"


with tempfile.TemporaryDirectory(prefix="rx-") as folder:
    path = f"{folder}/s"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(path)
        listener.listen(8)
"""


def alone(body: str) -> list[str]:
    """What ``body`` prints in a process of its own, where ``path`` is a Unix socket that
    ``listener`` listens on."""
    done = subprocess.run(
        [sys.executable, "-c", PREAMBLE + textwrap.indent(textwrap.dedent(body), " " * 8)],
        cwd=RECEIVER_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


@built_for
def test_no_other_socket_can_be_opened():
    kinds = ["AF_UNIX", "AF_NETLINK", "AF_PACKET", "AF_ALG", "AF_VSOCK"]
    said = alone(f"""
        assert refused(lambda: socket.socket(socket.AF_UNIX).connect(path)) == "allowed"
        print(network_sockets_only())
        for kind in {kinds}:
            print(refused(lambda: socket.socket(getattr(socket, kind), socket.SOCK_STREAM)))
        # The kernel uses the lower half of the number only, and so does the filter.
        libc = ctypes.CDLL(None, use_errno=True)
        libc.socket.argtypes = [ctypes.c_long] * 3
        print(refused(lambda: os.close(fd) if (fd := libc.socket((1 << 32) + 1, 1, 0)) >= 0
                      else (_ for _ in ()).throw(OSError(ctypes.get_errno(), ""))))
    """)
    assert said == ["True"] + ["EACCES"] * (len(kinds) + 1)


@built_for
def test_the_network_and_what_was_open_before_go_on():
    said = alone("""
        client = socket.socket(socket.AF_UNIX)
        assert network_sockets_only()
        client.connect(path)
        answering, _ = listener.accept()
        answering.sendall(b"still here")
        print(client.recv(20).decode())
        with socket.create_server(("127.0.0.1", 0)) as port:
            socket.create_connection(port.getsockname(), timeout=5).close()
        for family in (socket.AF_INET, socket.AF_INET6):
            for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                print(refused(lambda: socket.socket(family, kind).close()) != "EACCES")
        print(socket.getaddrinfo("localhost", 80, socket.AF_INET)[0][4])
    """)
    assert said == ["still here", *["True"] * 4, "('127.0.0.1', 80)"]


@built_for
def test_no_open_socket_can_be_turned_to_another_program():
    """What the receiver has open by then: its listener, connections to it, and the pair
    that wakes its event loop. No pair can be made any more: one end of a datagram pair
    could be pointed at another program."""
    said = alone("""
        one, other = socket.socketpair()
        client = socket.socket(socket.AF_UNIX)
        client.connect(path)
        answering, _ = listener.accept()
        assert network_sockets_only()
        client.close()
        other.close()
        for kept in (listener, answering, one):
            print(refused(lambda: kept.connect(path)))
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM, socket.SOCK_RAW, socket.SOCK_SEQPACKET):
            print(refused(lambda: socket.socketpair(socket.AF_UNIX, kind)))
    """)
    assert said == ["EINVAL", "EISCONN", "EISCONN"] + ["EACCES"] * 4


@built_for
def test_it_holds_for_every_thread_and_every_child():
    said = alone("""
        go, seen = threading.Event(), []
        unix = lambda: socket.socket(socket.AF_UNIX)
        def other():
            go.wait(10)
            seen.append(refused(unix))
        running = threading.Thread(target=other)
        running.start()
        assert network_sockets_only()
        go.set()
        running.join()
        later = threading.Thread(target=lambda: seen.append(refused(unix)))
        later.start()
        later.join()
        print(*seen)
        child = "import socket; socket.socket(socket.AF_UNIX)"
        done = subprocess.run([sys.executable, "-c", child], capture_output=True, text=True)
        print(done.stderr.splitlines()[-1])
        print(network_sockets_only())  # twice does no harm
    """)
    assert said == ["EACCES EACCES", "PermissionError: [Errno 13] Permission denied", "True"]


@built_for
def test_there_is_no_way_around_it():
    said = alone("""
        assert network_sockets_only()
        libc = ctypes.CDLL(None, use_errno=True)
        def call(number, *arguments):
            if libc.syscall(ctypes.c_long(number), *map(ctypes.c_long, arguments)) < 0:
                raise OSError(ctypes.get_errno(), "")
        print(refused(lambda: call(425, 1, 0)))  # io_uring_setup
        print(refused(lambda: call(0x40000000 + 41, socket.AF_UNIX, socket.SOCK_STREAM, 0)))
    """)
    assert said == ["EACCES", "EACCES"]


@pytest.mark.parametrize(
    ("what", "value"), [("platform.machine", lambda: "riscv64"), ("sys.platform", "darwin")]
)
def test_a_system_it_was_not_made_for_is_left_alone(monkeypatch, what, value):
    monkeypatch.setattr(f"wardrive_receiver.service.confine.{what}", value)
    assert confine.network_sockets_only() is False
    socket.socket(socket.AF_UNIX).close()


@pytest.mark.skipif(platform.machine() not in confine._MACHINES, reason="as above")
def test_a_kernel_that_takes_no_filter_is_not_said_to_hold():
    """A call that no kernel has stands for one without such filters."""
    said = alone("""
        from wardrive_receiver.service import confine
        for machine in confine._MACHINES.values():
            machine["seccomp"] = 9999
        print(network_sockets_only())
        print(refused(lambda: socket.socket(socket.AF_UNIX).close()))
    """)
    assert said == ["False", "allowed"]


def test_only_a_refusal_counts_as_one(monkeypatch):
    """Too many open files, say, is no sign of a filter."""

    def full(*_a, **_k):
        raise OSError(errno.EMFILE, "")

    monkeypatch.setattr(confine.socket, "socket", full)
    with pytest.raises(OSError, match="24"):
        confine._holds()


@pytest.mark.parametrize("machine", sorted(confine._MACHINES))
def test_every_step_of_the_filter_ends_in_an_answer(machine):
    """Worked through by hand for both machines: this one runs on one of them only."""
    of = confine._MACHINES[machine]
    code = confine._filter(of)
    steps = [struct.unpack("=HBBI", code[at : at + 8]) for at in range(0, len(code), 8)]

    def answer(audit: int, number: int, family: int) -> bool:
        data = {confine._MACHINE: audit, confine._NUMBER: number, confine._FAMILY: family}
        at = loaded = 0
        while True:
            code, yes, no, value = steps[at]
            at += 1
            if code == confine._ANSWER:
                return value == confine._ALLOW
            if code == confine._LOAD:
                loaded = data[value]
            elif loaded == value if code == confine._IF_EQUAL else loaded >= value:
                at += yes
            else:
                at += no

    read, foreign = 0, 0x40000003
    assert answer(of["audit"], read, 99)
    assert answer(of["audit"], of["socket"], socket.AF_INET)
    assert answer(of["audit"], of["socket"], socket.AF_INET6)
    for family in (0, 1, 3, 9, 11, 16, 17, 31, 38, 40):
        assert not answer(of["audit"], of["socket"], family)
    for family in (socket.AF_UNIX, socket.AF_INET):
        assert not answer(of["audit"], of["socketpair"], family)
    assert not answer(of["audit"], 425, 0)
    assert not answer(of["audit"], 0x40000000, 0)
    assert not answer(foreign, read, 0)
