"""The device that a Biscuit is in Home Assistant."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo

from .const import CONF_FIRMWARE, CONF_SERIAL, DOMAIN


@callback
def entry_for_device(hass: HomeAssistant, device_id: str) -> ConfigEntry | None:
    """The Biscuit that this device is, set up or not; ``None`` for any other device."""
    registry = dr.async_get(hass)
    # Asked by entry: how a device names its own differs between releases.
    for entry in hass.config_entries.async_entries(DOMAIN):
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            # Home Assistant used to make one device of a Biscuit that two
            # integrations had. It has split those since, and the id that the
            # one had, which an automation may name, still stands for them.
            if device_id in (device.id, getattr(device, "composite_device_id", None)):
                return entry
    return None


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
