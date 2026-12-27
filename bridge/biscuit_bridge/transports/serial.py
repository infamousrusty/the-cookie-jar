"""Serial / USB-CDC transport (contract v1; ADR-0026, workplan PR-05).

Implements the :class:`~biscuit_bridge.transports.base.Transport` protocol over
a line-delimited serial port (UART tap or a board's own USB-CDC console). It
owns one link to one device: it opens the port exclusively (``TIOCEXCL``, so a
second opener on the host cannot steal the line — ADR-P15 transport-layer
safety), turns the byte stream into bounded, framed lines with the shared
:class:`~biscuit_bridge.stream.LineAssembler`, writes one already-encoded
command line at a time, and reconnects with capped back-off when the port
disappears (USB re-enumeration, unplug). It gives the bytes no meaning; the
adapter decodes them and the session supervisor applies the per-session
budgets.

The ``locator`` is an opaque device path. A stable ``/dev/serial/by-path`` or
``/dev/serial/by-id`` symlink is the recommended locator because a CH340 clone
carries no serial number and ``/dev/ttyUSB*`` numbering is not stable across
re-enumeration; resolving a friendly name to a path is the registry's job, not
the transport's.

pyserial is blocking, so every port call runs in a worker thread and the async
surface stays responsive. The concrete port is injectable (``opener``) so the
framing, health and reconnection logic is unit-tested without hardware.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Protocol

from ..stream import LineAssembler
from .base import TransportHealth

if TYPE_CHECKING:
    import serial as _serial
else:
    try:
        import serial as _serial
    except ImportError:  # pragma: no cover - import guard for test environments
        _serial = None

log = logging.getLogger("biscuit_bridge.transport.serial")

DEFAULT_BAUD = 115200
DEFAULT_READ_SIZE = 256
DEFAULT_READ_TIMEOUT_S = 1.0
INITIAL_BACKOFF_S = 0.5
DEFAULT_MAX_BACKOFF_S = 8.0

# Short, non-sensitive link-down reasons (never the device path or payload).
DOWN_OPEN_FAILED = "open_failed"
DOWN_READ_FAILED = "read_failed"
DOWN_CLOSED = "closed"


class SerialPort(Protocol):
    """The slice of pyserial's ``Serial`` this transport uses."""

    def read(self, size: int) -> bytes: ...
    def write(self, data: bytes) -> int: ...
    def close(self) -> None: ...


PortOpener = Callable[[], SerialPort]


class _Prompt:
    """A pyserial port that hands over what has come, as soon as something has.

    pyserial's own ``read(size)`` waits for all of ``size`` or for the time limit, so a
    short answer would always come a whole time limit late.
    """

    __slots__ = ("_port",)

    def __init__(self, port: _serial.Serial) -> None:
        self._port = port

    def read(self, size: int) -> bytes:
        first = bytes(self._port.read(1))
        if not first or (more := min(self._port.in_waiting, size - 1)) < 1:
            return first
        return first + bytes(self._port.read(more))

    def write(self, data: bytes) -> int:
        return int(self._port.write(data) or 0)

    def close(self) -> None:
        self._port.close()


class TransportClosed(RuntimeError):
    """A write was attempted on a link that is closed or not yet open."""


class SerialTransport:
    """A :class:`Transport` over one serial port."""

    __slots__ = (
        "_closed",
        "_detail",
        "_lines",
        "_links",
        "_locator",
        "_max_backoff",
        "_open",
        "_opener",
        "_port",
        "_read_size",
        "name",
    )

    def __init__(
        self,
        locator: str,
        *,
        baud: int = DEFAULT_BAUD,
        name: str = "serial",
        read_size: int = DEFAULT_READ_SIZE,
        read_timeout: float = DEFAULT_READ_TIMEOUT_S,
        max_backoff: float = DEFAULT_MAX_BACKOFF_S,
        opener: PortOpener | None = None,
    ) -> None:
        if read_size < 1:
            raise ValueError("read_size must be at least 1")
        if max_backoff < INITIAL_BACKOFF_S:
            raise ValueError("max_backoff must be at least the initial back-off")
        self.name = name
        self._locator = locator
        self._read_size = read_size
        self._max_backoff = max_backoff
        self._opener = (
            opener if opener is not None else self._pyserial_opener(locator, baud, read_timeout)
        )
        self._port: SerialPort | None = None
        self._lines = LineAssembler()
        self._closed = False
        self._open = False
        self._detail = ""
        self._links = 0

    @staticmethod
    def _pyserial_opener(locator: str, baud: int, read_timeout: float) -> PortOpener:
        def _open() -> SerialPort:
            if _serial is None:
                raise TransportClosed("pyserial is not installed; install requirements.txt")
            # exclusive=True -> TIOCEXCL: refuse a second opener on this host.
            return _Prompt(_serial.Serial(locator, baud, timeout=read_timeout, exclusive=True))

        return _open

    # -- link lifecycle ------------------------------------------------------

    async def open(self) -> None:
        """Open the port. Idempotent; raises if the link is unusable."""
        if self._closed:
            raise TransportClosed("transport is closed")
        if self._port is not None:
            return
        await self._connect()

    async def close(self) -> None:
        """Close the link and release the port. Idempotent."""
        self._closed = True
        self._open = False
        self._detail = DOWN_CLOSED
        await self._drop_port()

    async def _connect(self) -> SerialPort:
        try:
            port = await asyncio.to_thread(self._opener)
        except Exception as exc:
            self._open = False
            self._detail = DOWN_OPEN_FAILED
            log.warning("serial %s open failed: %s", self.name, exc)
            raise
        self._port = port
        self._lines.reset()
        self._open = True
        self._links += 1
        self._detail = ""
        return port

    async def _drop_port(self) -> None:
        port, self._port = self._port, None
        if port is None:
            return
        try:
            await asyncio.to_thread(port.close)
        except Exception as exc:  # best-effort close
            log.debug("serial %s close failed: %s", self.name, exc)

    # -- data ----------------------------------------------------------------

    async def write_line(self, data: bytes, timeout: float) -> None:
        """Write one already-encoded command line, bounded by ``timeout`` seconds.

        The adapter supplies any line terminator; the transport writes the bytes
        verbatim. A timeout leaves the (uncancellable) worker write to finish on
        its own and raises :class:`TimeoutError` to the caller.
        """
        port = self._port
        if port is None or self._closed:
            raise TransportClosed("serial link is not open")
        await asyncio.wait_for(asyncio.to_thread(port.write, data), timeout)

    async def lines(self) -> AsyncIterator[str]:
        """Yield framed lines, reconnecting with capped back-off on link loss."""
        backoff = INITIAL_BACKOFF_S
        while not self._closed:
            port = self._port
            if port is None:
                try:
                    port = await self._connect()
                except Exception:
                    if self._closed:
                        break
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, self._max_backoff)
                    continue
                backoff = INITIAL_BACKOFF_S
            try:
                chunk = await asyncio.to_thread(port.read, self._read_size)
            except Exception as exc:
                self._open = False
                self._detail = DOWN_READ_FAILED
                log.warning("serial %s read failed: %s", self.name, exc)
                await self._drop_port()
                continue
            if not chunk:
                continue
            backoff = INITIAL_BACKOFF_S
            for line in self._lines.feed(chunk):
                yield line

    def health(self) -> TransportHealth:
        return TransportHealth(open=self._open, detail=self._detail, links=self._links)
