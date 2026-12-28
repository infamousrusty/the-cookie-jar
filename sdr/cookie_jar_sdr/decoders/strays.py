"""What a program has started besides, and left behind.

A program that somebody has taken over can start others, and take them out of its own group,
so that ending the group leaves them alone. The kernel gives such a process to us as soon as
its parent has gone, because we ask for that. Whatever we have as a child then and have not
started ourselves is ended.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import signal
from collections.abc import Iterator
from pathlib import Path
from typing import Final

log = logging.getLogger(__name__)

#: ``PR_SET_CHILD_SUBREAPER`` of ``linux/prctl.h``.
_TAKE_THEM_IN: Final = 36
#: A process that is ended leaves its own children to us, and so on.
_ROUNDS: Final = 200


class Strays:
    """For a process of its own that starts nothing but programs that decode."""

    def __init__(self) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(_TAKE_THEM_IN, 1, 0, 0, 0) != 0:
            log.warning("what a program leaves behind cannot be found: %s", ctypes.get_errno())
        self._ours: set[int] = set()
        #: Programs that have a process already, and their number is not known here yet.
        self._starting = 0

    @contextlib.contextmanager
    def starting(self) -> Iterator[None]:
        """While a program is being started, nobody can say whose a new child is."""
        self._starting += 1
        try:
            yield
        finally:
            self._starting -= 1

    def know(self, pid: int) -> None:
        self._ours.add(pid)

    def forget(self, pid: int) -> None:
        self._ours.discard(pid)

    def end(self) -> None:
        """End every child that we did not start."""
        if self._starting:
            return
        ended = 0
        for _ in range(_ROUNDS):
            strays = _children() - self._ours
            if not strays:
                break
            for pid in strays:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(pid, signal.SIGKILL)
                with contextlib.suppress(ChildProcessError):
                    os.waitpid(pid, 0)
                ended += 1
        if ended:
            log.warning("%d processes that a program has left behind were ended", ended)


def _children() -> set[int]:
    """The processes whose parent we are, by the list of all."""
    ours, found = str(os.getpid()).encode(), set()
    for folder in Path("/proc").iterdir():
        if folder.name.isdecimal():
            with contextlib.suppress(OSError, IndexError):
                # The name of the program stands in brackets, and can hold anything.
                said = (folder / "stat").read_bytes().rpartition(b")")[2].split()
                if said[1] == ours:
                    found.add(int(folder.name))
    return found


def end_all_others(user: int) -> None:
    """End every process of this user but this one, if that is who we are. Each decoder is a
    user of its own, so these can only be what an earlier one of us has left behind."""
    if user and os.getuid() == user:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(-1, signal.SIGKILL)
