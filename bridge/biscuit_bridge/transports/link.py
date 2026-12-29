"""One open link to a device, whatever it is made of, and keeping it open (ADR-0070).

A cable, a network connection, a Bluetooth connection of Home Assistant's and a port on
another machine all come down to the same three things: read bytes, write bytes, close.
That is a :class:`ByteLink`, and a function that opens one is a ``LinkOpener``. Everything
above is written once: :class:`KeptLink` opens it again when it ends, and the transports
on top of that make lines or frames of the bytes. A new way to reach a device is
therefore one new opener, and no adapter notices.

What holds on every route:

* **A write that does not finish ends the link.** Half a command would make the device
  read the next one wrongly.
* **One write at a time.**
* **It gives way.** Several radios serve one program at a time and hang up on the first
  when a second one calls, usually the owner's phone. A link that the other side has
  closed is opened again after a minute and not at once, or the two would take it from
  each other for ever.
* **Nothing that identifies a device is logged**: the kind of an error, never its text,
  which often holds an address or a path.

What travels over TCP is neither encrypted nor signed, because the radios offer no such
thing. So a connection goes to an address of this host or of the local network only, and
to the very address that was checked.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import itertools
import logging
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Protocol

from ..debug_log import Said
from ..preflight import LOCAL_NETWORK, THIS_HOST, resolve_within
from .base import TransportHealth

log = logging.getLogger("biscuit_bridge.transport")

READ_SIZE = 4096
CONNECT_TIMEOUT_S = 10.0
# How long a read waits for the first byte.
IDLE_S = 2.0
INITIAL_BACKOFF_S = 0.5
MAX_BACKOFF_S = 30.0
# A link that lasted this long was a working one: the next wait starts small again.
SOUND_AFTER_S = 60.0
# The wait after the other side has hung up.
GIVE_WAY_S = 60.0

# Short, non-sensitive reasons for a link that is down.
DOWN_OPEN_FAILED = "open_failed"
DOWN_READ_FAILED = "read_failed"
DOWN_WRITE_FAILED = "write_failed"
DOWN_HUNG_UP = "hung_up"
DOWN_CLOSED = "closed"


class LinkLost(ConnectionError):
    """The link ended, or was not there."""


class HungUp(LinkLost):
    """The other side closed the link in good order."""


# Why a link cannot be opened, in words that name no device and no place. The first ones
# are what the integration answers (``ha_boards``), then come this machine's, and the last
# ones are about a gateway (``gateways``).
CAUSES = frozenset(
    {
        "not_seen",
        "passive_only",
        "connect_failed",
        "not_allowed",
        "home_assistant_too_old",
        "integration_missing",
        "ha_unavailable",
        "in_use",
        "not_there",
        "no_permission",
        "gateway_away",
        "gateway_busy",
    }
)
_BY_NUMBER = {
    errno.ENOENT: "not_there",
    errno.ENODEV: "not_there",
    errno.ENXIO: "not_there",
    errno.EACCES: "no_permission",
    errno.EPERM: "no_permission",
    errno.EBUSY: "in_use",
    errno.EAGAIN: "in_use",  # locked by another program
}


def cause(exc: BaseException) -> str:
    """Why a link could not be opened, one of ``CAUSES``; empty when that is not known."""
    if isinstance(exc, LinkLost):
        return str(exc) if str(exc) in CAUSES else ""
    number = exc.errno if isinstance(exc, OSError) else None
    return _BY_NUMBER.get(number, "") if number is not None else ""


class ByteLink(Protocol):
    """One open link that carries bytes."""

    async def read(self) -> bytes:
        """What has arrived, or nothing when nothing came for a while. Raises when the
        link has ended."""
        ...

    async def write(self, data: bytes) -> None: ...

    async def close(self) -> None: ...


LinkOpener = Callable[[], Awaitable[ByteLink]]
_NUMBERS = itertools.count(1)


class KeptLink:
    """A link that is opened again when it ends."""

    __slots__ = (
        "_closed",
        "_detail",
        "_link",
        "_links",
        "_max_backoff",
        "_opened_at",
        "_opener",
        "_opening",
        "_retry",
        "_route",
        "_why",
        "_write_lock",
        "name",
        "number",
    )

    def __init__(
        self, opener: LinkOpener, *, name: str, max_backoff: float = MAX_BACKOFF_S
    ) -> None:
        if max_backoff < INITIAL_BACKOFF_S:
            raise ValueError("max_backoff must be at least the initial back-off")
        self.name = name
        #: For the debug log, which has the lines of several links in it.
        self.number = next(_NUMBERS)
        self._route = Said(name)
        self._opener = opener
        self._max_backoff = max_backoff
        self._link: ByteLink | None = None
        self._links = 0
        self._opening = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._retry = asyncio.Event()
        self._closed = False
        self._detail = ""
        self._why = ""
        self._opened_at = 0.0

    async def open(self) -> None:
        """Open the link. Idempotent; raises if it cannot be used."""
        if self._closed:
            raise LinkLost("transport is closed")
        await self._connect()

    async def close(self) -> None:
        """Close the link for good. Idempotent."""
        self._closed = True
        self._retry.set()
        await self._drop(DOWN_CLOSED)

    def retry_now(self) -> None:
        """Open the link again without waiting, if it is down."""
        self._retry.set()

    def health(self) -> TransportHealth:
        return TransportHealth(self._link is not None, self._detail, self._links, self._why)

    # -- for the transport on top ------------------------------------------------

    def _started(self) -> None:
        """A new link is there: what was left of the one before belongs to nothing."""

    async def _put(self, data: bytes, timeout: float) -> None:
        """Write all of ``data`` within ``timeout`` seconds, or end the link."""
        async with asyncio.timeout(timeout):
            await self._write_lock.acquire()
        try:
            link = self._link
            if link is None:
                raise LinkLost("the link is not open")
            try:
                async with asyncio.timeout(timeout):
                    await link.write(data)
            except BaseException:
                # Also when the caller was cancelled: part of it may be out.
                if self._link is link:
                    await self._drop(DOWN_CLOSED if self._closed else DOWN_WRITE_FAILED)
                raise
        finally:
            self._write_lock.release()

    async def _chunks(self) -> AsyncIterator[bytes]:
        """What arrives, over one link after the other. Empty: nothing for a while."""
        backoff = INITIAL_BACKOFF_S
        while not self._closed:
            link = self._link
            if link is None:
                try:
                    await self._connect()
                except Exception:
                    await self._wait(backoff)
                    backoff = min(backoff * 2, self._max_backoff)
                continue
            try:
                chunk = await link.read()
            except Exception as exc:
                hung_up = isinstance(exc, HungUp)
                if self._link is link and not self._closed:
                    log.warning("%s: link lost (%s)", self.name, type(exc).__name__)
                    await self._drop(DOWN_HUNG_UP if hung_up else DOWN_READ_FAILED)
                if asyncio.get_running_loop().time() - self._opened_at >= SOUND_AFTER_S:
                    backoff = INITIAL_BACKOFF_S
                await self._wait(GIVE_WAY_S if hung_up else backoff)
                backoff = min(backoff * 2, self._max_backoff)
                continue
            yield chunk

    # -- the link ------------------------------------------------------------------

    async def _connect(self) -> None:
        # The reader and the session may both want the link. A second one would throw the
        # first one out, at a radio that serves one program at a time.
        async with self._opening:
            if self._link is not None:
                return
            try:
                link = await self._opener()
            except Exception as exc:
                # Once, not at every try.
                level = logging.DEBUG if self._detail == DOWN_OPEN_FAILED else logging.WARNING
                self._detail, self._why = DOWN_OPEN_FAILED, cause(exc)
                why = Said(self._why or "not known")
                log.debug("link %d (%s) cannot be opened (%s)", self.number, self._route, why)
                log.log(level, "%s: open failed (%s)", self.name, type(exc).__name__)
                raise
            if self._closed:  # closed while it was being opened
                with contextlib.suppress(Exception):
                    await link.close()
                raise LinkLost("transport is closed")
            self._started()
            self._link = link
            self._detail = self._why = ""
            self._links += 1
            log.debug(
                "link %d (%s) is open, for the time %d", self.number, self._route, self._links
            )
            self._opened_at = asyncio.get_running_loop().time()

    async def _drop(self, detail: str) -> None:
        link, self._link = self._link, None
        self._detail = detail
        if link is None:
            return
        log.debug("link %d (%s) is closed (%s)", self.number, self._route, Said(detail))
        try:
            await link.close()
        except Exception as exc:  # the link is given up either way
            log.debug("%s: close failed (%s)", self.name, type(exc).__name__)

    async def _wait(self, seconds: float) -> None:
        """Wait before the next try, or until somebody asks for it or closes."""
        if self._closed:
            return
        self._retry.clear()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._retry.wait()


class TcpLink:
    """A TCP connection as a :class:`ByteLink`."""

    __slots__ = ("_idle", "_reader", "_writer")

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        *,
        idle: float = IDLE_S,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._idle = idle

    async def read(self) -> bytes:
        try:
            async with asyncio.timeout(self._idle):
                chunk = await self._reader.read(READ_SIZE)
        except TimeoutError:
            return b""
        if not chunk:
            raise HungUp("the other side closed the connection")
        return chunk

    async def write(self, data: bytes) -> None:
        self._writer.write(data)
        await self._writer.drain()

    async def close(self) -> None:
        self._writer.close()
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(1.0):
                await self._writer.wait_closed()


def tcp_link(host: str, port: int, *, connect_timeout: float = CONNECT_TIMEOUT_S) -> LinkOpener:
    """An opener for ``host``:``port``, if every address of it is on the local network."""

    async def _opener() -> ByteLink:
        async with asyncio.timeout(connect_timeout):
            addresses = await asyncio.to_thread(
                resolve_within, host, port, THIS_HOST + LOCAL_NETWORK
            )
            reader, writer = await asyncio.open_connection(addresses[0], port, limit=READ_SIZE)
        # A device that lost its power says no goodbye. Keep-alive finds out.
        sock = writer.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for option, value in (("TCP_KEEPIDLE", 30), ("TCP_KEEPINTVL", 10), ("TCP_KEEPCNT", 3)):
            if hasattr(socket, option):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)
        return TcpLink(reader, writer)

    return _opener
