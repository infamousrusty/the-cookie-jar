"""Connectivity binary sensor — the canonical HA 'is this node up?' signal.

Device class ``connectivity`` is the idiomatic Home Assistant way to surface a
node's up/down health. It is ``on`` when the Biscuit is connected and has been
heard from within the stale window, and ``off`` when it has dropped. The entity
itself stays available so it can report ``off`` rather than disappearing — which
is what lets a proxy-only deployment actually see a drop.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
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
    async_add_entities([BiscuitConnectivity(conn, entry, entry.data[CONF_ADDRESS])])


class BiscuitConnectivity(BinarySensorEntity):
    _attr_should_poll = False
    _attr_name = "Connectivity"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, conn: BiscuitConnection, entry: ConfigEntry, address: str) -> None:
        self._conn = conn
        self._address = address
        self._attr_unique_id = f"{address}_connectivity"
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

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()

    @property
    def is_on(self) -> bool:
        return self._conn.is_available()

    @property
    def extra_state_attributes(self) -> dict:
        return self._conn.health_snapshot()
