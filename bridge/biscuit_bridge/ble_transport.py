"""BLE GATT transport to a Biscuit device.

Implements the Biscuit's publicly documented BLE control surface (the same
protocol the Biscuit Manager app uses) with the cross-platform ``bleak``
library, so it runs headless on a Pi / Linux host with a Bluetooth adapter.

Protocol (verified — see docs/biscuit-ble-protocol.md):
  * Advertised service UUID 4fafc201-...-914b (match on the UUID; the advertised
    local name is "Biscuit" on every device).
  * Command characteristic ...26a8 (write), Response ...26a9 (notify).
  * You MUST subscribe to notifications before the device sends anything.
  * The device may emit TIME:REQUEST:; reply TIME:SYNC:<ISO-8601 offset>:.
  * Only one BLE central may be connected at a time.

Responsibilities here are transport only: discover, connect, subscribe, send a
command string, and hand each decoded line to a callback. Command *policy*
(which commands are allowed) lives in commands.py; parsing lives in parser.py;
the bounded reassembly of notifications into lines lives in stream.py.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .stream import LineAssembler

if TYPE_CHECKING:
    # Real types for the checker, whether or not bleak is installed locally.
    from bleak import BleakClient, BleakScanner
    from bleak.exc import (
        BleakBluetoothNotAvailableError,
        BleakBluetoothNotAvailableReason,
        BleakDBusError,
        BleakDeviceNotFoundError,
        BleakError,
    )
else:
    try:
        from bleak import BleakClient, BleakScanner
        from bleak.exc import (
            BleakBluetoothNotAvailableError,
            BleakBluetoothNotAvailableReason,
            BleakDBusError,
            BleakDeviceNotFoundError,
            BleakError,
        )
    except ImportError:  # pragma: no cover - import guard for test environments
        BleakClient = None
        BleakScanner = None

        class BleakError(Exception):
            """Stand-in so the error handling below can be named and tested."""

        # Without bleak nothing raises these.
        BleakBluetoothNotAvailableError = BleakDBusError = BleakDeviceNotFoundError = ()
        BleakBluetoothNotAvailableReason = None


log = logging.getLogger("biscuit_bridge.ble")

SERVICE_UUID = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
CMD_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a8"
RSP_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a9"
STATUS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26aa"
SETTINGS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26ab"


# How long a Biscuit is given between the subscription and the first write.
SETTLE_SECONDS = 1.0

# Why Bluetooth could not be used, as short fixed codes. They are what a
# command reply over MQTT carries: the library's own message can hold a
# device address, so it goes to the local log only.
NO_ADAPTER = "no_bluetooth_adapter"
BLUETOOTH_UNAVAILABLE = "bluetooth_unavailable"
DEVICE_NOT_FOUND = "device_not_found"
CONNECT_TIMEOUT = "connect_timeout"
BLUETOOTH_FAILED = "bluetooth_failed"
# The Biscuit is no longer there; and: it is, but did not take the command.
LINK_LOST = "link_lost"
COMMAND_NOT_SENT = "command_not_sent"
# Codes that describe this host rather than one device or one attempt.
HOST_CODES = frozenset({NO_ADAPTER, BLUETOOTH_UNAVAILABLE})
BLUETOOTH_CODES = HOST_CODES | {
    DEVICE_NOT_FOUND,
    CONNECT_TIMEOUT,
    COMMAND_NOT_SENT,
    BLUETOOTH_FAILED,
}
# D-Bus errors that mean the same: BlueZ is not running, the adapter is off.
_HOST_DBUS_ERRORS = frozenset(
    {"org.freedesktop.DBus.Error.ServiceUnknown", "org.bluez.Error.NotReady"}
)


# What bleak and the D-Bus connection below it raise. EOFError: the system bus
# closed the connection, as when its daemon is restarted.
_FAILURES = (BleakError, TimeoutError, OSError, EOFError)


class BluetoothError(Exception):
    """Bluetooth could not be used for a discover, a connect or a command.

    An expected condition on a host without (working) Bluetooth, not a defect:
    the caller reports ``code`` and logs one line, with no traceback.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail

    @property
    def about_host(self) -> bool:
        """True when the host has no usable Bluetooth at all."""
        return self.code in HOST_CODES


def _not_available_code(reason: BleakBluetoothNotAvailableReason) -> str:
    """No adapter that can connect to a Biscuit, or one that cannot be used now."""
    absent = (
        BleakBluetoothNotAvailableReason.NO_BLUETOOTH,
        BleakBluetoothNotAvailableReason.NO_BLE_CENTRAL_ROLE,
    )
    return NO_ADAPTER if reason in absent else BLUETOOTH_UNAVAILABLE


def bluetooth_error(exc: BaseException) -> BluetoothError:
    """Classify a failure from bleak, D-Bus or the connect timeout."""
    detail = str(exc).strip()
    if isinstance(exc, TimeoutError):
        return BluetoothError(CONNECT_TIMEOUT, detail)
    if isinstance(exc, BleakBluetoothNotAvailableError):
        # Its text is the message and the reason in one tuple.
        return BluetoothError(_not_available_code(exc.reason), str(exc.args[0]))
    if isinstance(exc, BleakDeviceNotFoundError):
        return BluetoothError(DEVICE_NOT_FOUND, detail)
    if isinstance(exc, BleakDBusError) and exc.dbus_error in _HOST_DBUS_ERRORS:
        return BluetoothError(BLUETOOTH_UNAVAILABLE, detail)
    if isinstance(exc, BleakError):
        return BluetoothError(BLUETOOTH_FAILED, detail)
    # OSError: the system D-Bus socket is missing or refuses (no host D-Bus).
    # EOFError: it was there and has gone.
    return BluetoothError(BLUETOOTH_UNAVAILABLE, detail or type(exc).__name__)


@dataclass
class DiscoveredDevice:
    address: str
    name: str
    rssi: int | None = None

    def as_dict(self) -> dict:
        return {"address": self.address, "name": self.name, "rssi": self.rssi}


def iso_local_now() -> str:
    """Current local time as ISO-8601 with a +HH:MM / -HH:MM offset."""
    s = datetime.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    return s[:-2] + ":" + s[-2:]


def _require_bleak() -> None:
    if BleakClient is None:
        raise RuntimeError("bleak is not installed; install requirements.txt to use BLE transport")


async def discover(timeout: float = 8.0) -> list[DiscoveredDevice]:
    """Return Biscuit devices in range (matched by service UUID)."""
    _require_bleak()
    try:
        found = await BleakScanner.discover(timeout=timeout, return_adv=True)
    except _FAILURES as exc:
        raise bluetooth_error(exc) from exc
    out: list[DiscoveredDevice] = []
    for addr, (dev, adv) in found.items():
        uuids = [u.lower() for u in (adv.service_uuids or [])]
        if SERVICE_UUID in uuids:
            out.append(
                DiscoveredDevice(
                    address=addr,
                    name=getattr(dev, "name", None) or "Biscuit",
                    rssi=getattr(adv, "rssi", None),
                )
            )
    return out


LineHandler = Callable[[str], None]


class BiscuitBleClient:
    """A connection to a single Biscuit over BLE.

    Only one central may be connected to a Biscuit at a time; this class owns
    exactly one connection. Notifications from the Response characteristic are
    reassembled into lines (bounded: see ``stream.LineAssembler``) and passed
    to ``on_line``. Answering TIME:REQUEST: is the caller's job (the runner
    rate limits it); a time sync is sent once on connect.

    ``on_lost`` is called once when a link that stood ends without
    ``disconnect`` having been called. A link that ends while it is being made
    is a failed ``connect`` instead.
    """

    def __init__(
        self, address: str, on_line: LineHandler, on_lost: Callable[[], None] | None = None
    ):
        _require_bleak()
        self.address = address
        self._on_line = on_line
        self._on_lost = on_lost
        self._client: BleakClient | None = None
        self._standing = False  # connected and set up
        self._releasing: asyncio.Task[None] | None = None
        self._lines = LineAssembler()

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def connect(self, timeout: float = 25.0) -> None:
        """Connect and subscribe; raises :class:`BluetoothError` when that fails."""
        self._standing = False
        self._client = BleakClient(
            self.address, disconnected_callback=self._handle_end, timeout=timeout
        )
        try:
            await self._client.connect()
            self._lines.reset()
            await self._client.start_notify(RSP_CHAR, self._handle_notify)
        except _FAILURES as exc:
            raise bluetooth_error(exc) from exc
        # Give the device a moment, then proactively sync time (the reference
        # client does this; the device may also prompt with TIME:REQUEST:).
        await asyncio.sleep(SETTLE_SECONDS)
        await self.send_time_sync()
        self._standing = True
        log.info("connected to Biscuit %s", self.address)

    async def disconnect(self) -> None:
        client, self._client = self._client, None
        if self._releasing is not None:
            await asyncio.wait({self._releasing})
        if client is None:
            return
        try:
            await client.stop_notify(RSP_CHAR)
        except Exception as exc:  # best-effort: link may already be gone
            log.debug("stop_notify during disconnect failed: %s", exc)
        await self._release(client)

    async def _release(self, client: BleakClient) -> None:
        """Let go of the link and of what bleak holds for it, a D-Bus connection."""
        try:
            await client.disconnect()
        except _FAILURES as exc:
            # bleak has let go of it all the same.
            log.warning("the Biscuit was not released cleanly: %s", bluetooth_error(exc))

    def _handle_end(self, client: BleakClient) -> None:
        """Called by bleak when the link ends, also when it was asked to."""
        if not self._standing or client is not self._client:
            return
        self._standing = False
        self._client = None
        # bleak keeps its D-Bus connection until it is told to disconnect.
        self._releasing = asyncio.get_running_loop().create_task(self._release(client))
        if self._on_lost is not None:
            self._on_lost()

    def _handle_notify(self, _handle, data: bytearray) -> None:
        for line in self._lines.feed(data):
            try:
                self._on_line(line)
            except Exception:  # a handler fault must not kill the link
                log.exception("line handler raised")

    async def send(self, cmd: str) -> None:
        """Write one command; raises :class:`BluetoothError` when it did not go out."""
        client = self._live()
        try:
            await client.write_gatt_char(CMD_CHAR, cmd.encode("utf-8"), response=False)
        except _FAILURES as exc:
            raise self._failed(client, exc) from exc

    async def send_time_sync(self) -> None:
        await self.send(f"TIME:SYNC:{iso_local_now()}:")

    async def read_status(self) -> bytes:
        client = self._live()
        try:
            return bytes(await client.read_gatt_char(STATUS_CHAR))
        except _FAILURES as exc:
            raise self._failed(client, exc) from exc

    def _live(self) -> BleakClient:
        if self._client is None or not self._client.is_connected:
            raise BluetoothError(LINK_LOST, "")
        return self._client

    @staticmethod
    def _failed(client: BleakClient, exc: Exception) -> BluetoothError:
        """Why an operation on a link that stood came to nothing."""
        error = bluetooth_error(exc)
        if error.about_host:
            return error
        return BluetoothError(COMMAND_NOT_SENT if client.is_connected else LINK_LOST, error.detail)
