"""Connectivity binary sensor — the canonical HA 'is this node up?' signal.

Device class ``connectivity`` is the idiomatic Home Assistant way to surface a
node's up/down health. It is ``on`` while the Biscuit is connected, and ``off`` when
it is not. A link that is lost is given a moment to come back first; the Link sensor
shows every loss at once. The entity itself stays available so it can report ``off``
rather than disappearing, which is what lets a proxy-only deployment see a drop.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_ADDRESS
from .coordinator import BiscuitConnection
from .entity import BiscuitEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    conn: BiscuitConnection = entry.runtime_data
    async_add_entities([BiscuitConnectivity(conn, entry, entry.data[CONF_ADDRESS])])


class BiscuitConnectivity(BiscuitEntity, BinarySensorEntity):
    _attr_translation_key = "connectivity"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, conn: BiscuitConnection, entry: ConfigEntry, address: str) -> None:
        super().__init__(conn, entry, address)
        self._attr_unique_id = f"{address}_connectivity"

    @property
    def is_on(self) -> bool:
        return self._conn.is_available()

    @property
    def extra_state_attributes(self) -> dict:
        return self._conn.health_snapshot()
