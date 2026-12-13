"""Connection runtime for one Biscuit, over Home Assistant's Bluetooth stack.

Crucially this does NOT require a Bluetooth adapter on the Home Assistant host:
``async_ble_device_from_address`` + ``establish_connection`` route the GATT
connection over the best available path, including an **ESPHome Bluetooth Proxy**
node with active connections. Proxy-only deployments are first-class.

Parsing, data minimisation and command policy are the project's shared,
unit-tested core (vendored under ./core/). This module is the HA/Bluetooth glue.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .const import CMD_CHAR, DEFAULT_MIN_RSSI, RSP_CHAR
from .core.identity import MacMode, is_locally_administered, pseudonymise
from .core.parser import (
    APObservation,
    BTObservation,
    ErrorFrame,
    STAObservation,
    TimeRequest,
    parse_line,
)

_LOGGER = logging.getLogger(__name__)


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
            raise RuntimeError(f"{self.address} not reachable via any adapter or Bluetooth proxy")
        self._client = await establish_connection(
            BleakClientWithServiceCache, ble_device, self.address
        )
        await self._client.start_notify(RSP_CHAR, self._on_notify)
        self.connected = True
        self.last_error = ""
        self._notify_listeners()
        _LOGGER.info("connected to Biscuit %s", self.address)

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
