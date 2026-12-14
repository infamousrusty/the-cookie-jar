"""Stand-ins for the Bluetooth link and the clock, shared by the tests."""

from __future__ import annotations

import asyncio

ADDRESS = "AA:BB:CC:DD:EE:FF"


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
        if self._link.close_error is not None:
            raise self._link.close_error

    async def write_gatt_char(self, _char, data, response=False) -> None:
        if self._link.write_error is not None:
            raise self._link.write_error
        self.writes.append(bytes(data))

    def send(self, data: bytes) -> None:
        """Deliver one notification, as the Bluetooth stack would."""
        self.notify(None, bytearray(data))


class FakeLink:
    """Stands in for ``establish_connection`` and the device lookup."""

    def __init__(self) -> None:
        self.clients: list[FakeClient] = []
        self.reachable = True
        self.establish_error: Exception | None = None
        self.subscribe_error: Exception | None = None
        self.close_error: Exception | None = None
        self.write_error: Exception | None = None
        self.drop_while_subscribing = False
        self.hold: asyncio.Event | None = None  # set to delay establish_connection
        self.establishing = 0
        self._callbacks: dict[FakeClient, object] = {}

    @property
    def client(self) -> FakeClient:
        return self.clients[-1]

    def device_from_address(self, _hass, _address, connectable=True):
        return object() if self.reachable else None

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
    """Replaces the ``time`` module inside the coordinator only.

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
