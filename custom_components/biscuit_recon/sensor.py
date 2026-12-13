"""Sensor entities for a Biscuit (connection state, scan state, observations).

Observation sensors go ``unavailable`` when the Biscuit drops, so Home
Assistant's device page / device-health reflects reality for proxy-only
deployments. The health-oriented sensors (Link, Last seen, Connection path)
stay available so they can report the dropout itself.
"""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_ADDRESS, CONF_FIRMWARE, CONF_SERIAL, DOMAIN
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
            BiscuitLastSeenSensor(conn, entry, address),
            BiscuitConnectionPathSensor(conn, entry, address),
        ]
    )


class _BiscuitSensor(SensorEntity):
    _attr_should_poll = False
    # When False, the sensor follows the device's health (unavailable on drop).
    _always_available = False

    def __init__(self, conn: BiscuitConnection, entry: ConfigEntry, address: str) -> None:
        self._conn = conn
        self._address = address
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={("bluetooth", address)},
            name=entry.title,
            manufacturer="BiscuitProject",
            model="Biscuit (BLE)",
            serial_number=entry.data.get(CONF_SERIAL),
            sw_version=entry.data.get(CONF_FIRMWARE),
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._conn.add_listener(self._handle_update))

    @property
    def available(self) -> bool:
        if self._always_available:
            return True
        return self._conn.is_available()

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


class BiscuitLinkSensor(_BiscuitSensor):
    _attr_name = "Link"
    _attr_icon = "mdi:bluetooth-connect"
    _always_available = True  # must report the disconnected state itself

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


class BiscuitLastSeenSensor(_BiscuitSensor):
    """When the node was last heard from — a core self-diagnostic signal."""

    _attr_name = "Last seen"
    _attr_icon = "mdi:clock-check-outline"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _always_available = True

    @property
    def unique_id(self) -> str:
        return f"{self._address}_last_seen"

    @property
    def native_value(self):
        if self._conn.last_seen is None:
            return None
        return datetime.fromtimestamp(self._conn.last_seen, tz=UTC)

    @property
    def extra_state_attributes(self) -> dict:
        since = self._conn.seconds_since_seen()
        return {"seconds_since_seen": round(since, 1) if since is not None else None}


class BiscuitConnectionPathSensor(_BiscuitSensor):
    """How this Biscuit is reached (proxy vs local adapter) and via which scanner."""

    _attr_name = "Connection path"
    _attr_icon = "mdi:transit-connection-variant"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _always_available = True

    @property
    def unique_id(self) -> str:
        return f"{self._address}_conn_path"

    @property
    def native_value(self) -> str:
        return self._conn.connection_path

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "source": self._conn.connection_source,
            "connect_failures": self._conn.connect_failures,
        }
