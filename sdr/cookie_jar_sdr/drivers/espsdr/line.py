"""The serial line to a board, and how it is opened without a reset where that is possible.

Linux raises the two control lines DTR and RTS whenever a serial device is opened. On most
boards they are wired to the reset and to the pin that chooses the boot loader. So they are let
go again at once, in the order that leaves the chip running.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import select
import stat
import struct
import termios
import time
from typing import Final

from ..base import RadioError

#: What the firmware speaks after its start, and the other rate that it knows. By native USB
#: the rate has no meaning.
BAUDS: Final = {2_000_000: termios.B2000000, 1_000_000: termios.B1000000}
_CHUNK: Final = 1 << 16
_NOT_THERE: Final = frozenset({errno.ENOENT, errno.ENXIO, errno.ENODEV, errno.EIO})


class NoWords(RadioError):
    """What comes is no line, but something else."""


class SerialLine:
    """An open serial device that nobody else gets meanwhile."""

    def __init__(self, path: str) -> None:
        flags = os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC
        try:
            self._end = os.open(path, flags)
        except OSError as exc:
            raise _trouble(exc) from None
        try:
            if not stat.S_ISCHR(os.fstat(self._end).st_mode) or not os.isatty(self._end):
                raise RadioError("wrong_setting", "SDR_SERIAL names something else than a port")
            # The first is what other programs ask for, the second is what Linux obeys.
            fcntl.flock(self._end, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.ioctl(self._end, termios.TIOCEXCL)
            self.set_baud(next(iter(BAUDS)))
        except OSError as exc:
            os.close(self._end)
            raise _trouble(exc) from None
        except BaseException:
            os.close(self._end)
            raise
        #: What has come and was not asked for yet.
        self._waiting = bytearray()

    # --- how the line is ---

    def set_baud(self, baud: int) -> None:
        """Eight bits, nothing translated, and no change of the control lines at the end."""
        speed = BAUDS[baud]
        control = termios.CS8 | termios.CREAD | termios.CLOCAL
        nothing: list[bytes | int] = [b"\0"] * termios.NCCS
        way: list[int | list[bytes | int]] = [0, 0, control, 0, speed, speed, nothing]
        try:
            termios.tcsetattr(self._end, termios.TCSANOW, way)
        except termios.error:
            raise RadioError("radio_failed", "the port does not take this speed") from None

    def set_lines(self, *, dtr: bool | None = None, rts: bool | None = None) -> None:
        """Raise or lower them. What is no real port has none, and needs none."""
        for bit, wanted in ((termios.TIOCM_RTS, rts), (termios.TIOCM_DTR, dtr)):
            if wanted is not None:
                order = termios.TIOCMBIS if wanted else termios.TIOCMBIC
                with contextlib.suppress(OSError):
                    fcntl.ioctl(self._end, order, struct.pack("I", bit))

    # --- what goes over it ---

    def write(self, data: bytes, patience_s: float = 1.0) -> None:
        """Send all of it."""
        end, rest = time.monotonic() + patience_s, memoryview(data)
        while len(rest):
            try:
                rest = rest[os.write(self._end, rest) :]
            except BlockingIOError:
                if not select.select([], [self._end], [], max(0.0, end - time.monotonic()))[1]:
                    raise RadioError("no_answer", "the board takes nothing") from None
            except OSError as exc:
                raise _trouble(exc) from None

    def _fetch(self, patience_s: float) -> bool:
        """Take in what has come. Gives whether there was anything."""
        try:
            if not select.select([self._end], [], [], max(0.0, patience_s))[0]:
                return False
            data = os.read(self._end, _CHUNK)
        except BlockingIOError:
            return False
        except OSError as exc:
            raise _trouble(exc) from None
        if not data:
            raise RadioError("radio_lost", "the port has closed")
        self._waiting += data
        return True

    def peek(self, count: int, end: float) -> bytearray:
        """What waits, once that is so many bytes or the time is over. It stays there."""
        while len(self._waiting) < count and self._fetch(end - time.monotonic()):
            pass
        return self._waiting

    def drop(self, count: int) -> None:
        """So many bytes have been understood."""
        del self._waiting[:count]

    def take(self, count: int, end: float) -> bytes | None:
        """Exactly so many bytes, or ``None`` if they did not come in time."""
        if len(self.peek(count, end)) < count:
            return None
        data = bytes(self._waiting[:count])
        self.drop(count)
        return data

    def take_line(self, longest: int, end: float) -> bytes | None:
        """What comes before the end of the line, or ``None`` if none came in time."""
        searched = 0
        while (place := self._waiting.find(b"\n", searched, longest + 2)) < 0:
            searched = len(self._waiting)
            if searched > longest:
                raise NoWords("radio_failed", "the board sends something else than words")
            if not self._fetch(end - time.monotonic()):
                return None
        line = bytes(self._waiting[:place])
        self.drop(place + 1)
        return line.rstrip(b"\r")

    def close(self) -> None:
        # Its number can belong to something else by the next time.
        port, self._end = self._end, -1
        if port < 0:
            return
        with contextlib.suppress(OSError, termios.error):
            # What the board does not take any more must not hold up the end.
            termios.tcflush(port, termios.TCIOFLUSH)
        with contextlib.suppress(OSError):
            fcntl.ioctl(port, termios.TIOCNXCL)
        with contextlib.suppress(OSError):
            os.close(port)


def _trouble(exc: OSError) -> RadioError:
    """What went wrong with the port, without its name."""
    if exc.errno in _NOT_THERE:
        return RadioError("radio_lost", "the port is not there")
    if exc.errno in (errno.EACCES, errno.EPERM):
        return RadioError("no_permission", "the agent may not open the port")
    if exc.errno in (errno.EBUSY, errno.EWOULDBLOCK):
        return RadioError("radio_busy")
    return RadioError("radio_failed", os.strerror(exc.errno or 0))
