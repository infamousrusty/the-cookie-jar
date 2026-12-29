"""Each service opens the kinds of sockets that its work needs, and no others.

The services of one machine meet at Unix sockets, and only few of them have anything to do
with a network. What a service does not need it gives up before it begins: ``socket()`` then
answers "permission denied" for every other kind, in all of its threads, in the programs that
it starts, and until it ends. A container without a network says the same. This holds where
the services share a container with something that has one.

It is a seccomp filter (``seccomp(2)``), which needs no rights and cannot be taken off again.
It also refuses io_uring, which opens sockets by itself, and the system calls of another
architecture, which have other numbers.
"""

from __future__ import annotations

import ctypes
import errno
import platform
import socket
import struct
import sys
from collections.abc import Iterable, Mapping
from typing import Final

# How the kernel names each machine (linux/audit.h), and the numbers of the calls that differ
# between them.
_MACHINES: Final[Mapping[str, Mapping[str, int]]] = {
    "x86_64": {"audit": 0xC000003E, "socket": 41, "socketpair": 53, "seccomp": 317},
    "aarch64": {"audit": 0xC00000B7, "socket": 198, "socketpair": 199, "seccomp": 277},
}
_IO_URING_SETUP: Final = 425
# From this number on x86_64 has a second set of calls, those of the x32 ABI.
_X32: Final = 0x40000000

_PR_SET_NO_NEW_PRIVS: Final = 38  # without it the filter would need a right
_SECCOMP_SET_MODE_FILTER: Final = 1
_SECCOMP_FILTER_FLAG_TSYNC: Final = 1  # for the threads that run already, too

_LOAD, _IF_EQUAL, _IF_AT_LEAST, _ANSWER = 0x20, 0x15, 0x35, 0x06
_ALLOW: Final = 0x7FFF0000
_REFUSE: Final = 0x00050000 | errno.EACCES
# Where ``struct seccomp_data`` has the call's number, the machine and the first argument.
# Of the argument the kernel uses the lower half, which comes first on both machines.
_NUMBER, _MACHINE, _FAMILY = 0, 4, 16

#: Packets from any protocol. Only root may open such a socket, and nothing here does.
_NEVER: Final = 17  # AF_PACKET


class _Program(ctypes.Structure):
    """``struct sock_fprog``."""

    _fields_ = (("length", ctypes.c_ushort), ("code", ctypes.c_char_p))


def program(machine: Mapping[str, int], families: Iterable[int]) -> bytes:
    """The filter. A step is an instruction, its value, and for a comparison how many of the
    following steps to leave out when it holds, and when it does not."""
    allowed = sorted(set(families))
    # The answers come last: first the refusal, then the permission.
    left = len(allowed)
    steps = [
        (_LOAD, _MACHINE, 0, 0),
        (_IF_EQUAL, machine["audit"], 0, left + 6),
        (_LOAD, _NUMBER, 0, 0),
        (_IF_AT_LEAST, _X32, left + 4, 0),
        (_IF_EQUAL, _IO_URING_SETUP, left + 3, 0),
        (_IF_EQUAL, machine["socket"], 1, 0),
        (_IF_EQUAL, machine["socketpair"], 0, left + 2),
        (_LOAD, _FAMILY, 0, 0),
        *((_IF_EQUAL, family, left - at, 0) for at, family in enumerate(allowed)),
        (_ANSWER, _REFUSE, 0, 0),
        (_ANSWER, _ALLOW, 0, 0),
    ]
    return b"".join(struct.pack("=HBBI", code, yes, no, value) for code, value, yes, no in steps)


def _holds() -> bool:
    """Whether another kind of socket is refused now. Tried, not concluded: an emulated
    machine may take the filter and do nothing with it."""
    try:
        socket.socket(_NEVER, socket.SOCK_RAW).close()
    except PermissionError as exc:
        # Without the filter an ordinary user gets EPERM here.
        return exc.errno == errno.EACCES
    except OSError:
        return False
    return False


def only_sockets(*families: int) -> bool:
    """Open no other kinds of sockets from here on. Gives whether the kernel sees to it."""
    machine = _MACHINES.get(platform.machine())
    if sys.platform != "linux" or machine is None or struct.calcsize("P") != 8:
        return False
    code = program(machine, families)
    whole = _Program(len(code) // 8, code)
    libc = ctypes.CDLL(None, use_errno=True)
    number = ctypes.c_long
    libc.prctl(_PR_SET_NO_NEW_PRIVS, number(1), number(0), number(0), number(0))
    libc.syscall(
        number(machine["seccomp"]),
        number(_SECCOMP_SET_MODE_FILTER),
        number(_SECCOMP_FILTER_FLAG_TSYNC),
        ctypes.byref(whole),
    )
    return _holds()
