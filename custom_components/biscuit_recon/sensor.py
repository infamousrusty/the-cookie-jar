"""Sensor entities for a Biscuit (connection state, scan state, observations)."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_ADDRESS, DOMAIN
from .coordinator import BiscuitConnection


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    conn: BiscuitConnection = entry.runtime_data
    address = entry.data[CONF_ADDRESS]
    async_add_entities(
        [
            BiscuitLinkSensor(conn, entry, address),
            BiscuitScanStateSensor(conn, entry, address),
            BiscuitLastBtSensor(conn, entry, address),
            BiscuitLastApSensor(conn, entry, address),
        ]
    )


class _BiscuitSensor(SensorEntity):
    _attr_should_poll = False

    def __init__(self, conn: BiscuitConnection, entry: ConfigEntry, address: str) -> None:
        self._conn = conn
        self._address = address
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={("bluetooth", address)},
            name=entry.title,
            manufacturer="BiscuitProject",
            model="Biscuit (BLE)",
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._conn.add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


class BiscuitLinkSensor(_BiscuitSensor):
    _attr_name = "Link"
    _attr_icon = "mdi:bluetooth-connect"

    @property
    def unique_id(self) -> str:
        return f"{self._address}_link"

    @property
    def native_value(self) -> str:
        return "connected" if self._conn.connected else "disconnected"


class BiscuitScanStateSensor(_BiscuitSensor):
    _attr_name = "Scan state"
    _attr_icon = "mdi:radar"

    @property
    def unique_id(self) -> str:
        return f"{self._address}_scan"

    @property
    def native_value(self) -> str:
        return self._conn.scan_state

    @property
    def extra_state_attributes(self) -> dict:
        return dict(self._conn.counts)


class BiscuitLastBtSensor(_BiscuitSensor):
    _attr_name = "Last BT observation"
    _attr_icon = "mdi:bluetooth"

    @property
    def unique_id(self) -> str:
        return f"{self._address}_bt"

    @property
    def native_value(self):
        return (self._conn.last_bt or {}).get("id")

    @property
    def extra_state_attributes(self) -> dict:
        return self._conn.last_bt or {}


class BiscuitLastApSensor(_BiscuitSensor):
    _attr_name = "Last Wi-Fi AP"
    _attr_icon = "mdi:wifi"

    @property
    def unique_id(self) -> str:
        return f"{self._address}_ap"

    @property
    def native_value(self):
        return (self._conn.last_ap or {}).get("ssid")

    @property
    def extra_state_attributes(self) -> dict:
        return self._conn.last_ap or {}
