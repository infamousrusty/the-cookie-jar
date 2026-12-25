"""What every entity of one Biscuit has in common: the device it belongs to."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo

from .const import CONF_FIRMWARE, CONF_SERIAL, DOMAIN


def biscuit_device_info(entry: ConfigEntry, address: str) -> DeviceInfo:
    """The Home Assistant device for the Biscuit at ``address``."""
    return DeviceInfo(
        identifiers={(DOMAIN, address)},
        connections={("bluetooth", address)},
        name=entry.title,
        manufacturer="BiscuitProject",
        model="Biscuit (BLE)",
        serial_number=entry.data.get(CONF_SERIAL),
        sw_version=entry.data.get(CONF_FIRMWARE),
    )
