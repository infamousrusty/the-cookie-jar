"""Once it has started, the receiver opens sockets to the network only.

It is the part that reads files from the network, and what it needs is little: its port,
its admin socket, and now and then a connection to fetch a lookup list. So before the port
opens it gives up every other kind of socket: Unix sockets, through which programs on one
machine reach each other (the system's message bus is one), and the kernel's own.
``socket()`` answers "permission denied" to those from then on, in every thread and until
the process ends. What is open stays open: requests on the admin socket are taken as
before.

This is a seccomp filter (``seccomp(2)``). It needs no rights and cannot be taken off
again. It also refuses the ways around itself: ``socketpair()``, because one end of a
datagram pair can be pointed at another program's socket; io_uring, which opens sockets by
itself; and the system calls of another architecture, which have other numbers. Pairs were
only needed for the event loop, which is there by then.
"""

from __future__ import annotations

import ctypes
import errno
import platform
import socket
import struct
import sys

# Of each machine that the app is built for: how the kernel names it (linux/audit.h), and
# the numbers of the calls that differ between them.
_MACHINES = {
    "x86_64": {"audit": 0xC000003E, "socket": 41, "socketpair": 53, "seccomp": 317},
    "aarch64": {"audit": 0xC00000B7, "socket": 198, "socketpair": 199, "seccomp": 277},
}
_IO_URING_SETUP = 425
# From this number on x86_64 has a second set of calls, those of the x32 ABI.
_X32 = 0x40000000

_PR_SET_NO_NEW_PRIVS = 38  # without it the filter would need a right
_SECCOMP_SET_MODE_FILTER = 1
_SECCOMP_FILTER_FLAG_TSYNC = 1  # for the threads that run already, too

_LOAD, _IF_EQUAL, _IF_AT_LEAST, _ANSWER = 0x20, 0x15, 0x35, 0x06
_ALLOW = 0x7FFF0000
_REFUSE = 0x00050000 | errno.EACCES
# Where ``struct seccomp_data`` has the call's number, the machine and the first argument.
# Of the argument the kernel uses the lower half, which comes first on both machines.
_NUMBER, _MACHINE, _FAMILY = 0, 4, 16


class _Program(ctypes.Structure):
    """``struct sock_fprog``."""

    _fields_ = (("length", ctypes.c_ushort), ("code", ctypes.c_char_p))


def _filter(machine: dict[str, int]) -> bytes:
    """The filter. A step is an instruction, its value, and for a comparison how many of
    the following steps to leave out when it holds, and when it does not."""
    steps = (
        (_LOAD, _MACHINE, 0, 0),
        (_IF_EQUAL, machine["audit"], 0, 8),
        (_LOAD, _NUMBER, 0, 0),
        (_IF_AT_LEAST, _X32, 6, 0),
        (_IF_EQUAL, _IO_URING_SETUP, 5, 0),
        (_IF_EQUAL, machine["socketpair"], 4, 0),
        (_IF_EQUAL, machine["socket"], 0, 4),
        (_LOAD, _FAMILY, 0, 0),
        (_IF_EQUAL, socket.AF_INET, 2, 0),
        (_IF_EQUAL, socket.AF_INET6, 1, 0),
        (_ANSWER, _REFUSE, 0, 0),
        (_ANSWER, _ALLOW, 0, 0),
    )
    return b"".join(struct.pack("=HBBI", code, yes, no, value) for code, value, yes, no in steps)


def _holds() -> bool:
    """Whether another kind of socket is refused now. Tried, not concluded: an emulated
    machine may take the filter and do nothing with it."""
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
    except PermissionError:
        return True
    return False


def network_sockets_only() -> bool:
    """Open no other kind of socket from here on. Returns whether the kernel sees to it."""
    machine = _MACHINES.get(platform.machine())
    if sys.platform != "linux" or machine is None or struct.calcsize("P") != 8:
        return False
    code = _filter(machine)
    program = _Program(len(code) // 8, code)
    libc = ctypes.CDLL(None, use_errno=True)
    number = ctypes.c_long
    libc.prctl(_PR_SET_NO_NEW_PRIVS, number(1), number(0), number(0), number(0))
    libc.syscall(
        number(machine["seccomp"]),
        number(_SECCOMP_SET_MODE_FILTER),
        number(_SECCOMP_FILTER_FLAG_TSYNC),
        ctypes.byref(program),
    )
    return _holds()
