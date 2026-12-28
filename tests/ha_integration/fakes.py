"""Stand-ins for the Bluetooth link and the clock, shared by the tests."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace

from homeassistant.components.bluetooth import BaseHaRemoteScanner

from custom_components.the_cookie_jar.core.catalogue import STOP_COMMANDS

ADDRESS = "AA:BB:CC:DD:EE:FF"


class Scanner:
    """The part of a Bluetooth scanner the integration reads: its identity.

    Passes for one of ``kind``, Home Assistant's class of it: a proxy, unless given.
    """

    def __init__(
        self, source: str, name: str | None = None, *, kind: type = BaseHaRemoteScanner
    ) -> None:
        self.source = source
        self.name = name
        self._kind = kind

    @property
    def __class__(self) -> type:
        return self._kind


class ScannerDevice:
    """One scanner's view of a device, as the Bluetooth manager returns it."""

    def __init__(self, scanner: Scanner) -> None:
        self.scanner = scanner


class CharacteristicNotFound(Exception):
    """What a read of a characteristic the device does not have raises."""


def _confirms_a_stop(command: bytes) -> bytes | None:
    word = command.decode().split(":")[1]
    return f"RSP:{word}:OK\n".encode() if word in STOP_COMMANDS else None


class FakeClient:
    """The part of a bleak client the integration uses, with fault injection."""

    def __init__(self, link: FakeLink) -> None:
        self._link = link
        self.notify = None
        self.writes: list[bytes] = []
        self.closed = False
        self.unsubscribed = False

    async def start_notify(self, _char, callback) -> None:
        if self._link.subscribe_error is not None:
            raise self._link.subscribe_error
        self.notify = callback
        if self._link.drop_while_subscribing:
            self._link.drop(self)

    async def stop_notify(self, _char) -> None:
        if self._link.close_error is not None:
            raise self._link.close_error
        self.unsubscribed = True

    async def disconnect(self) -> None:
        self.closed = True
        if self._link.hold_closing is not None:
            await self._link.hold_closing.wait()
        if self._link.close_error is not None:
            raise self._link.close_error

    async def read_gatt_char(self, char) -> bytearray:
        self._link.reads.append(char)
        if char not in self._link.readable:
            raise CharacteristicNotFound(char)
        return bytearray(self._link.readable[char])

    async def write_gatt_char(self, _char, data, response=False) -> None:
        if self._link.write_error is not None:
            raise self._link.write_error
        if self._link.hold_writing is not None:
            await self._link.hold_writing.wait()
        self.writes.append(bytes(data))
        if self._link.answer is not None:
            self.send(self._link.answer)
        if self._link.answers is not None and (answer := self._link.answers(bytes(data))):
            self.send(answer)

    def send(self, data: bytes) -> None:
        """Deliver one notification, as the Bluetooth stack would."""
        self.notify(None, bytearray(data))


class FakeLink:
    """Stands in for ``establish_connection`` and the Bluetooth manager's lookups.

    ``reachable`` is whether a scanner that can open connections hears the
    device; ``passive_scanners`` are scanners that hear it and cannot connect
    (a proxy without active connections).
    """

    def __init__(self) -> None:
        self.clients: list[FakeClient] = []
        self.reachable = True
        self.passive_scanners: list[Scanner] = []
        self.connectable_scanners: list[Scanner] = []  # named in the connection path
        self.readable: dict[str, bytes] = {}  # characteristic -> value
        self.reads: list[str] = []
        self.establish_error: Exception | None = None
        self.subscribe_error: Exception | None = None
        self.close_error: Exception | None = None
        self.write_error: Exception | None = None
        self.answer: bytes | None = None  # what comes back before a write returns
        # What comes back for a command that was written. Like a Biscuit, for a stop.
        self.answers: Callable[[bytes], bytes | None] | None = _confirms_a_stop
        self.drop_while_subscribing = False
        self.hold: asyncio.Event | None = None  # set to delay establish_connection
        self.hold_closing: asyncio.Event | None = None  # and to delay a disconnect
        self.hold_writing: asyncio.Event | None = None  # and a write
        self.establishing = 0
        # When it was last heard; None: it is heard all the time.
        self.heard_at: float | None = None
        self._callbacks: dict[FakeClient, object] = {}

    @property
    def client(self) -> FakeClient:
        return self.clients[-1]

    def device_from_address(self, _hass, _address, connectable=True):
        """Like the manager: the passive history holds every scanner's devices."""
        if self.reachable or (not connectable and self.passive_scanners):
            return object()
        return None

    def last_service_info(self, _hass, _address, connectable=True):
        """Like the manager: when the device was last heard, by the integration's clock."""
        if self.device_from_address(_hass, _address, connectable) is None:
            return None
        from custom_components.the_cookie_jar import link

        now = link.time.monotonic() + 0.001
        return SimpleNamespace(time=now if self.heard_at is None else self.heard_at)

    def scanner_devices(self, _hass, _address, connectable=True):
        scanners = self.connectable_scanners + ([] if connectable else self.passive_scanners)
        return [ScannerDevice(s) for s in scanners]

    async def establish(self, _cls, _device, _name, disconnected_callback=None, **_kwargs):
        self.establishing += 1
        if self.hold is not None:
            await self.hold.wait()
        if self.establish_error is not None:
            raise self.establish_error
        client = FakeClient(self)
        self._callbacks[client] = disconnected_callback
        self.clients.append(client)
        return client

    def drop(self, client: FakeClient | None = None) -> None:
        """The link is lost: the stack calls the disconnected callback."""
        client = client or self.client
        self._callbacks[client](client)


class FakeClock:
    """Replaces the ``time`` module inside the connection and its keeper only.

    The event loop keeps the real clock, so timers still run.
    """

    def __init__(self) -> None:
        self.mono = 1000.0
        self.wall = 1_800_000_000.0

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds
