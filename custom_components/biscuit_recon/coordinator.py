"""Connection runtime for one Biscuit, over Home Assistant's Bluetooth stack.

Crucially this does NOT require a Bluetooth adapter on the Home Assistant host:
``async_ble_device_from_address`` + ``establish_connection`` route the GATT
connection over the best available path, including an **ESPHome Bluetooth Proxy**
node with active connections. Proxy-only deployments are first-class.

Parsing, data minimisation and command policy are the project's shared,
unit-tested core (vendored under ./core/). This module is the HA/Bluetooth glue.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .const import (
    CMD_CHAR,
    DEFAULT_MIN_RSSI,
    DIS_FIRMWARE_CHAR,
    DIS_SERIAL_CHAR,
    DIS_SOFTWARE_CHAR,
    RSP_CHAR,
    SETTINGS_CHAR,
    STALE_AFTER_SECONDS,
    STATUS_CHAR,
)
from .core.identity import MacMode, is_locally_administered, pseudonymise
from .core.onboarding import extract_firmware, extract_serial
from .core.parser import (
    APObservation,
    BTObservation,
    ErrorFrame,
    STAObservation,
    TimeRequest,
    parse_line,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class DeviceProbe:
    """What a connect-time probe could read from a Biscuit over GATT.

    Either field may be None if the device does not expose it (e.g. a DIY unit
    with no provisioned serial). Onboarding decides what to do with that.
    """

    serial: str | None = None
    firmware: str | None = None


async def _read_text(client, char: str) -> str | None:
    try:
        raw = await client.read_gatt_char(char)
    except Exception:  # characteristic may be absent
        return None
    text = bytes(raw).decode("utf-8", "replace").strip()
    return text or None


async def async_probe_device(hass: HomeAssistant, address: str) -> DeviceProbe:
    """Connect to a Biscuit once and read the serial and firmware it exposes.

    Used by claim-based onboarding to verify what the user entered. Reads the
    documented Status ("JSON health") then Settings ("JSON config")
    characteristics, extracting serial/firmware from their JSON, and falls back
    to the standard DIS Serial/Firmware/Software characteristics. Raises
    ConnectionError if the device can't be reached; otherwise returns a
    DeviceProbe whose fields are None when the device exposes nothing — the
    caller fails closed on a missing required factor.

    NOTE: the exact GATT location of the serial/firmware on a Biscuit is not
    fixed in the public protocol; this tries the documented read characteristics
    and the standard DIS slots. Confirm against hardware and pin the source
    (see docs/onboarding.md). This is the only step not grounded in the
    confirmed protocol.
    """
    from bleak_retry_connector import (
        BleakClientWithServiceCache,
        establish_connection,
    )

    ble_device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if ble_device is None:
        raise ConnectionError(f"{address} not reachable via any adapter or Bluetooth proxy")
    client = await establish_connection(BleakClientWithServiceCache, ble_device, address)
    serial: str | None = None
    firmware: str | None = None
    try:
        # Documented JSON characteristics first.
        for char in (STATUS_CHAR, SETTINGS_CHAR):
            text = await _read_text(client, char)
            if not text:
                continue
            try:
                obj = json.loads(text)
            except (ValueError, TypeError):
                continue
            serial = serial or extract_serial(obj)
            firmware = firmware or extract_firmware(obj)
        # Standard Device Information Service as a fallback for each field.
        if serial is None:
            serial = await _read_text(client, DIS_SERIAL_CHAR)
        if firmware is None:
            firmware = await _read_text(client, DIS_FIRMWARE_CHAR) or await _read_text(
                client, DIS_SOFTWARE_CHAR
            )
    finally:
        try:
            await client.disconnect()
        except Exception as exc:  # best-effort cleanup
            _LOGGER.debug("disconnect after probe failed: %s", exc)
    return DeviceProbe(serial=serial, firmware=firmware)


class BiscuitConnection:
    """Owns the GATT connection to a single Biscuit and its live state."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        *,
        mac_mode: MacMode = MacMode.HASHED,
        mac_hash_key: bytes = b"",
        min_rssi: int = DEFAULT_MIN_RSSI,
    ) -> None:
        self.hass = hass
        self.address = address
        self.mac_mode = mac_mode
        self.mac_hash_key = mac_hash_key
        self.min_rssi = min_rssi

        self._client = None
        self._buf = ""
        self._listeners: list[Callable[[], None]] = []

        # live state surfaced to entities
        self.connected = False
        self.scan_state = "idle"
        self.counts: Counter = Counter()
        self.last_bt: dict | None = None
        self.last_ap: dict | None = None
        self.last_error: str = ""

        # self-diagnostics / health (surfaced to HA device health)
        self.last_seen: float | None = None  # monotonic-ish wall clock
        self.connection_path: str = "unknown"  # "proxy" | "local" | "unknown"
        self.connection_source: str = ""  # scanner/proxy name
        self.connect_failures = 0

    # -- entity update plumbing -----------------------------------------

    @callback
    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)

        def _remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _remove

    @callback
    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            cb()

    # -- connection ------------------------------------------------------

    async def async_connect(self) -> None:
        from bleak_retry_connector import (
            BleakClientWithServiceCache,
            establish_connection,
        )

        if self.connected and self._client is not None:
            return

        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            self.connect_failures += 1
            raise RuntimeError(f"{self.address} not reachable via any adapter or Bluetooth proxy")
        try:
            self._client = await establish_connection(
                BleakClientWithServiceCache, ble_device, self.address
            )
            await self._client.start_notify(RSP_CHAR, self._on_notify)
        except Exception:
            self.connect_failures += 1
            raise
        self.connected = True
        self.last_error = ""
        self.last_seen = time.time()
        self._update_connection_path()
        self._notify_listeners()
        _LOGGER.info(
            "connected to Biscuit %s via %s",
            self.address,
            self.connection_source or self.connection_path,
        )

    @callback
    def _update_connection_path(self) -> None:
        """Best-effort: record which scanner reaches this Biscuit, and its kind.

        Lets a proxy-only deployment see *how* each Biscuit is reached, and which
        proxy/adapter, so a dropped node can be diagnosed. Kept best-effort and
        fail-safe: any failure here must never break the BLE link.
        """
        try:
            devices = bluetooth.async_scanner_devices_by_address(
                self.hass, self.address, connectable=True
            )
        except Exception:
            return
        if not devices:
            return
        scanner = devices[0].scanner
        self.connection_source = str(
            getattr(scanner, "name", None) or getattr(scanner, "source", "") or "unknown"
        )
        # A local HCI adapter identifies as hciN; anything else reaching us is a
        # remote scanner (an ESPHome Bluetooth Proxy). Reported as best-effort.
        src = (getattr(scanner, "source", "") or "").lower()
        if src.startswith("hci"):
            self.connection_path = "local"
        elif src:
            self.connection_path = "proxy"
        else:
            self.connection_path = "unknown"

    async def async_disconnect(self) -> None:
        if self._client is not None:
            try:
                await self._client.stop_notify(RSP_CHAR)
            except Exception as exc:  # best-effort: link may already be gone
                _LOGGER.debug("stop_notify during disconnect failed: %s", exc)
            try:
                await self._client.disconnect()
            except Exception as exc:  # best-effort cleanup
                _LOGGER.debug("disconnect failed: %s", exc)
        self._client = None
        self.connected = False
        self.scan_state = "idle"
        self._notify_listeners()

    async def async_send(self, cmd: str) -> None:
        if not self.connected or self._client is None:
            await self.async_connect()
        await self._client.write_gatt_char(CMD_CHAR, cmd.encode("utf-8"), response=False)

    # -- notify handling -------------------------------------------------

    def _on_notify(self, _char, data: bytearray) -> None:
        self.last_seen = time.time()
        self._buf += bytes(data).decode("utf-8", "replace")
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.strip()
            if line:
                self._handle_line(line)
        self._notify_listeners()

    def _handle_line(self, line: str) -> None:
        result = parse_line(line)
        if isinstance(result, BTObservation):
            if result.rssi < self.min_rssi:
                return
            if is_locally_administered(result.mac) and self.mac_mode == MacMode.TRUNCATED:
                pass
            display_id = pseudonymise(result.mac, self.mac_mode, self.mac_hash_key)
            self.counts["bt"] += 1
            self.last_bt = {
                "id": display_id,
                "name": result.name,
                "rssi": result.rssi,
                "type": result.dev_type,
            }
        elif isinstance(result, APObservation):
            self.counts["ap"] += 1
            self.last_ap = {
                "ssid": result.ssid,
                "bssid": result.bssid,
                "channel": result.channel,
                "band": result.band,
                "rssi": result.rssi,
                "security": result.security,
            }
        elif isinstance(result, STAObservation):
            self.counts["sta"] += 1
        elif isinstance(result, ErrorFrame):
            self.last_error = result.error
        elif isinstance(result, TimeRequest):
            self.hass.async_create_task(self._send_time_sync())

    async def _send_time_sync(self) -> None:
        import datetime

        now = datetime.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        iso = now[:-2] + ":" + now[-2:]
        try:
            await self.async_send(f"TIME:SYNC:{iso}:")
        except Exception as exc:  # time sync is best-effort, not fatal
            _LOGGER.debug("time sync send failed: %s", exc)

    def set_scan_state(self, state: str) -> None:
        self.scan_state = state
        self._notify_listeners()

    # -- health / self-diagnostics --------------------------------------

    def seconds_since_seen(self) -> float | None:
        """Seconds since any data was last received, or None if never."""
        if self.last_seen is None:
            return None
        return max(0.0, time.time() - self.last_seen)

    def is_available(self) -> bool:
        """Health signal for HA: connected and seen within the stale window.

        A proxy-only deployment uses this to tell when a Biscuit has dropped even
        though the integration is still loaded.
        """
        if not self.connected:
            return False
        since = self.seconds_since_seen()
        if since is None:
            return True  # connected but idle (no scan running) is still "up"
        return since < STALE_AFTER_SECONDS

    def health_snapshot(self) -> dict:
        since = self.seconds_since_seen()
        return {
            "connected": self.connected,
            "available": self.is_available(),
            "connection_path": self.connection_path,
            "connection_source": self.connection_source,
            "seconds_since_seen": round(since, 1) if since is not None else None,
            "connect_failures": self.connect_failures,
            "scan_state": self.scan_state,
            "counts": dict(self.counts),
            "last_error": self.last_error,
        }
