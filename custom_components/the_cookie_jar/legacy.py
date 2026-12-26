"""A Biscuit that was set up before the integration was renamed (ADR-0034).

The integration used to be Biscuit Recon, domain ``biscuit_recon``. Home
Assistant cannot change the domain of a config entry, so the config flow offers
to take the Biscuit over: the old entry is deleted and a new one made from its
data and options.

What else a person set about it is carried across the rename here. Home
Assistant keeps the registry record of a deleted entity for 30 days and restores
it when the same integration adds that entity again; ``async_adopt`` makes that
work for the new name too, so entity ids stay and history continues, also when
the old entry was deleted by hand. What was set for the device is kept from the
moment of taking over.

A power cut can come between the two: Home Assistant writes its config entries a
second after a change, and its registries ten seconds after, each when it is due,
or three minutes while it is starting. What was not written is then found as it
was, the entities, the device or both, belonging to an entry that is gone, and is
adopted just the same.

The old integration's files stay in Home Assistant until a person removes them.
Until then Home Assistant also discovers every Biscuit for it, and offers it
under both names; ``async_close_old_discoveries`` closes the old offers.
"""

from __future__ import annotations

import logging
from typing import TypedDict

from homeassistant.config_entries import SOURCE_BLUETOOTH, ConfigEntry
from homeassistant.const import ATTR_RESTORED
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.util.hass_dict import HassKey

from .const import CONF_ADDRESS, DOMAIN, LEGACY_DOMAIN

_LOGGER = logging.getLogger(__name__)


class _DeviceSettings(TypedDict):
    """What a person can set about a device."""

    name_by_user: str | None
    area_id: str | None
    labels: set[str]
    disabled_by: dr.DeviceEntryDisabler | None


# By address, between the old entry's deletion and the new one's set-up.
_TAKEN_OVER: HassKey[dict[str, _DeviceSettings]] = HassKey(f"{DOMAIN}_taken_over")


@callback
def old_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """The Biscuits that are still in the old integration, disabled or not."""
    return hass.config_entries.async_entries(LEGACY_DOMAIN, include_ignore=False)


@callback
def old_entry(hass: HomeAssistant, address: str) -> ConfigEntry | None:
    """The old integration's entry for this Biscuit."""
    return next((entry for entry in old_entries(hass) if entry.unique_id == address), None)


def _settings(hass: HomeAssistant, device: dr.DeviceEntry) -> _DeviceSettings:
    # An old device may name an area or a label that was deleted since. For a new
    # one Home Assistant refuses that.
    areas, labels = ar.async_get(hass), lr.async_get(hass)
    by_user = dr.DeviceEntryDisabler.USER
    return _DeviceSettings(
        name_by_user=device.name_by_user,
        area_id=device.area_id if areas.async_get_area(device.area_id or "") else None,
        labels={label for label in device.labels if labels.async_get_label(label)},
        # Not when it was off because its entry was: the new entry is on.
        disabled_by=by_user if device.disabled_by is by_user else None,
    )


@callback
def _device_left(hass: HomeAssistant, address: str) -> dr.DeviceEntry | None:
    """The old integration's device for this Biscuit, once its entry is gone."""
    if old_entry(hass, address) is not None:
        return None
    registry = dr.async_get(hass)
    for item in registry.devices:  # the devices, or in earlier releases their ids
        device = registry.async_get(item) if isinstance(item, str) else item
        if device is not None and (LEGACY_DOMAIN, address) in device.identifiers:
            return device
    return None


async def async_take_over(hass: HomeAssistant, old: ConfigEntry) -> None:
    """Delete the old entry, which ends its connection, and keep the device's settings."""
    address = old.data[CONF_ADDRESS]
    # An entry is one Biscuit, and has one device once it has been set up.
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), old.entry_id):
        hass.data.setdefault(_TAKEN_OVER, {})[address] = _settings(hass, device)
    result = await hass.config_entries.async_remove(old.entry_id)
    if result["require_restart"]:
        _LOGGER.warning(
            "Biscuit Recon did not let go of %s: restart Home Assistant if it does not connect",
            old.title,
        )


@callback
def async_adopt(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Give ``entry`` what is left of the old one: the device's settings, the entities.

    Run before the platforms are set up, which then find the device and their
    unique ids there and use them. Once adopted there is nothing left to find.
    """
    address = entry.data[CONF_ADDRESS]
    registry, devices = er.async_get(hass), dr.async_get(hass)
    prefix = f"{address}_"

    settings = hass.data.get(_TAKEN_OVER, {}).pop(address, None)
    if settings is None and not dr.async_entries_for_config_entry(devices, entry.entry_id):
        left = _device_left(hass, address)
        settings = _settings(hass, left) if left else None
    if settings is not None:
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={(DOMAIN, address)}
        )
        devices.async_update_device(device.id, **settings)

    # What a power cut left: still there, and of an entry that is not.
    stranded = [
        entity
        for entity in registry.entities.values()
        if entity.platform == LEGACY_DOMAIN
        and entity.unique_id.startswith(prefix)
        and hass.config_entries.async_get_entry(entity.config_entry_id or "") is None
        and not registry.async_get_entity_id(entity.domain, entry.domain, entity.unique_id)
    ]
    for entity in stranded:
        state = hass.states.get(entity.entity_id)
        if state is not None and state.attributes.get(ATTR_RESTORED):
            # "Unavailable", which Home Assistant writes at its start for an entity
            # that no integration has. Earlier releases then refuse to move it.
            hass.states.async_remove(entity.entity_id)
        registry.async_update_entity_platform(
            entity.entity_id, entry.domain, new_config_entry_id=entry.entry_id
        )

    kept = len(stranded)
    for domain, platform, unique_id in list(registry.deleted_entities):
        if (
            platform != LEGACY_DOMAIN
            or not unique_id.startswith(prefix)
            or registry.async_get_entity_id(domain, entry.domain, unique_id)
        ):
            continue
        restored = registry.async_get_or_create(
            domain, LEGACY_DOMAIN, unique_id, config_entry=entry
        )
        registry.async_update_entity_platform(
            restored.entity_id, entry.domain, new_config_entry_id=entry.entry_id
        )
        kept += 1
    if kept:
        _LOGGER.info("%s: %d entities kept from Biscuit Recon", entry.title, kept)


@callback
def async_close_old_discoveries(hass: HomeAssistant) -> None:
    """Close the old integration's offers to add a Biscuit it has discovered."""
    flows = hass.config_entries.flow
    for flow in flows.async_progress_by_handler(LEGACY_DOMAIN):
        if flow["context"].get("source") == SOURCE_BLUETOOTH:
            flows.async_abort(flow["flow_id"])
