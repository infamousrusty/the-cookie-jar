"""A serial port as a link: a board's own USB console or a USB cable (ADR-0026).

The port is opened exclusively (``TIOCEXCL``), so a second program on the host cannot
take the line. The locator is a device path; ``/dev/serial/by-id`` or ``by-path`` is the
right kind, because a CH340 clone carries no serial number and ``/dev/ttyUSB*`` changes
its number when something is plugged in again. Choosing one is the registry's job.

pyserial blocks, so it works in threads.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from .lines import LineTransport
from .link import READ_SIZE, ByteLink, LinkLost, LinkOpener

if TYPE_CHECKING:
    import serial as _serial
else:
    try:
        import serial as _serial
    except ImportError:  # pragma: no cover - import guard for test environments
        _serial = None

DEFAULT_BAUD = 115200
IDLE_S = 1.0
WRITE_TIMEOUT_S = 5.0
# USB comes back within a second or two of a restart, and nobody else is kept out.
MAX_BACKOFF_S = 8.0


class SerialPort(Protocol):
    """The part of pyserial's ``Serial`` that is used here."""

    @property
    def in_waiting(self) -> int: ...

    def read(self, size: int) -> bytes: ...
    def write(self, data: bytes) -> int | None: ...
    def close(self) -> None: ...


PortOpener = Callable[[], SerialPort]


class SerialLink:
    """An open serial port as a :class:`~biscuit_bridge.transports.link.ByteLink`."""

    __slots__ = ("_port", "_reading", "_writing")

    def __init__(self, port: SerialPort) -> None:
        self._port = port
        self._reading = threading.Lock()
        self._writing = threading.Lock()

    def _read(self) -> bytes:
        # The first byte is waited for, the rest is taken as it lies there: asking for
        # many bytes at once would hold every short answer back for the whole time-out.
        with self._reading:
            first = self._port.read(1)
            if not first or (more := min(self._port.in_waiting, READ_SIZE)) < 1:
                return first
            return first + self._port.read(more)

    def _write(self, data: bytes) -> None:
        with self._writing:
            self._port.write(data)

    def _close(self) -> None:
        # Not under a read or write that is still going on: the number of a closed file
        # can be given to another one at once. Both end by themselves, within IDLE_S and
        # WRITE_TIMEOUT_S.
        with self._reading, self._writing:
            self._port.close()

    async def read(self) -> bytes:
        return await asyncio.to_thread(self._read)

    async def write(self, data: bytes) -> None:
        await asyncio.to_thread(self._write, data)

    async def close(self) -> None:
        await asyncio.to_thread(self._close)


def _port_opener(locator: str, baud: int) -> PortOpener:
    def _open() -> SerialPort:
        if _serial is None:
            raise LinkLost("pyserial is not installed")
        port: SerialPort = _serial.Serial(
            locator, baud, timeout=IDLE_S, write_timeout=WRITE_TIMEOUT_S, exclusive=True
        )
        return port

    return _open


def serial_link(
    locator: str, *, baud: int = DEFAULT_BAUD, opener: PortOpener | None = None
) -> LinkOpener:
    """An opener for the port at ``locator``, which nobody else can open meanwhile."""
    open_port = opener or _port_opener(locator, baud)

    async def _opener() -> ByteLink:
        return SerialLink(await asyncio.to_thread(open_port))

    return _opener


class SerialTransport(LineTransport):
    """Lines of text over one serial port."""

    __slots__ = ()

    def __init__(
        self,
        locator: str,
        *,
        baud: int = DEFAULT_BAUD,
        name: str = "serial",
        opener: PortOpener | None = None,
    ) -> None:
        super().__init__(
            serial_link(locator, baud=baud, opener=opener), name=name, max_backoff=MAX_BACKOFF_S
        )
