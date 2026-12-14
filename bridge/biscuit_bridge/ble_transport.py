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
else:
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError:  # pragma: no cover - import guard for test environments
        BleakClient = None
        BleakScanner = None

log = logging.getLogger("biscuit_bridge.ble")

SERVICE_UUID = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
CMD_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a8"
RSP_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a9"
STATUS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26aa"
SETTINGS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26ab"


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
    found = await BleakScanner.discover(timeout=timeout, return_adv=True)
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
    """

    def __init__(self, address: str, on_line: LineHandler):
        _require_bleak()
        self.address = address
        self._on_line = on_line
        self._client: BleakClient | None = None
        self._lines = LineAssembler()

    @property
    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def connect(self, timeout: float = 25.0) -> None:
        self._client = BleakClient(self.address, timeout=timeout)
        await self._client.connect()
        self._lines.reset()
        await self._client.start_notify(RSP_CHAR, self._handle_notify)
        # Give the device a moment, then proactively sync time (the reference
        # client does this; the device may also prompt with TIME:REQUEST:).
        await asyncio.sleep(1.0)
        await self.send_time_sync()
        log.info("connected to Biscuit %s", self.address)

    async def disconnect(self) -> None:
        if self._client is None:
            return
        try:
            await self._client.stop_notify(RSP_CHAR)
        except Exception as exc:  # best-effort: link may already be gone
            log.debug("stop_notify during disconnect failed: %s", exc)
        try:
            await self._client.disconnect()
        finally:
            self._client = None

    def _handle_notify(self, _handle, data: bytearray) -> None:
        for line in self._lines.feed(data):
            try:
                self._on_line(line)
            except Exception:  # a handler fault must not kill the link
                log.exception("line handler raised")

    async def send(self, cmd: str) -> None:
        client = self._client
        if client is None or not client.is_connected:
            raise RuntimeError("not connected")
        await client.write_gatt_char(CMD_CHAR, cmd.encode("utf-8"), response=False)

    async def send_time_sync(self) -> None:
        await self.send(f"TIME:SYNC:{iso_local_now()}:")

    async def read_status(self) -> bytes:
        client = self._client
        if client is None or not client.is_connected:
            raise RuntimeError("not connected")
        return bytes(await client.read_gatt_char(STATUS_CHAR))
