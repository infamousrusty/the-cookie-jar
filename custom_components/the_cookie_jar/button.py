"""Buttons on a Biscuit's device page: start a passive scan, stop a scan, let go of it.

A claimed Biscuit reports nothing until it is told to scan, and a deployment
that reaches its Biscuits only through a Bluetooth proxy has no other operator
surface (ADR-0015, which refines ADR-0011). These buttons are that minimum:
the two scans a user wants first, and stop.

They are deliberately not a second way to run the catalogue:

* only passive commands are offered: nothing that transmits, captures
  credential material, needs arguments, or is audited, and never an attack;
* a button cannot run a gated command even if its key were changed to one,
  because it goes through ``async_run_command(..., allow_gated=False)``, where
  the shared core refuses every gated key whatever the options say;
* everything else stays on the ``run_command`` action, behind the interlocks.

"Release for 10 minutes" sends the Biscuit nothing. It ends the link, so that the
phone app can have it, and Home Assistant takes it back afterwards (ADR-0038).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import async_release, async_run_command, async_stop_scan
from .const import CONF_ADDRESS
from .core import audit
from .core.audit import Caller
from .core.catalogue import INDEX, CommandSpec
from .entity import biscuit_device_info

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class BiscuitButtonDescription(ButtonEntityDescription):
    """One button. ``command_key`` is a catalogue key, or None for stop."""

    command_key: str | None


BUTTONS: tuple[BiscuitButtonDescription, ...] = (
    BiscuitButtonDescription(
        key="scan_bt",
        translation_key="scan_bt",
        icon="mdi:bluetooth-audio",
        command_key="sniffbt_all",
    ),
    BiscuitButtonDescription(
        key="scan_wifi",
        translation_key="scan_wifi",
        icon="mdi:access-point",
        command_key="scan_all",
    ),
    BiscuitButtonDescription(
        key="stop_scan",
        translation_key="stop_scan",
        icon="mdi:stop-circle-outline",
        command_key=None,
    ),
)
RELEASE = ButtonEntityDescription(
    key="release",
    translation_key="release",
    icon="mdi:bluetooth-off",
    entity_category=EntityCategory.CONFIG,
)


def is_passive(spec: CommandSpec) -> bool:
    """True for a command a button may offer: one for everyone that asks for nothing.

    Whoever may press a button may press this one, so it only listens or stops
    (ADR-0036), transmits nothing, is not audited and needs no arguments.
    """
    return spec.for_everyone and not (spec.audited or spec.active or spec.requires_args)


def offered_buttons() -> list[BiscuitButtonDescription]:
    """The buttons whose command is still passive in the vendored catalogue.

    The catalogue is shared with the bridge and can change under this module.
    A key that has gone, or has become gated, loses its button rather than
    turning into a control for something stronger.
    """
    offered = []
    for description in BUTTONS:
        if description.command_key is not None:
            spec = INDEX.get(description.command_key)
            if spec is None or not is_passive(spec):
                _LOGGER.error(
                    "button %s is not offered: command %s is not a passive catalogue command",
                    description.key,
                    description.command_key,
                )
                continue
        offered.append(description)
    return offered


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    address = entry.data[CONF_ADDRESS]
    async_add_entities(
        [
            *(BiscuitButton(entry, address, description) for description in offered_buttons()),
            BiscuitReleaseButton(entry, address, RELEASE),
        ]
    )


class _Button(ButtonEntity):
    """Always available: a press that comes to nothing says why."""

    _attr_has_entity_name = True

    def __init__(
        self, entry: ConfigEntry, address: str, description: ButtonEntityDescription
    ) -> None:
        self.entity_description = description
        self._entry = entry
        self._attr_unique_id = f"{address}_btn_{description.key}"
        self._attr_device_info = biscuit_device_info(entry, address)


class BiscuitButton(_Button):
    """Sends one fixed command to the Biscuit when pressed, and connects first if need be."""

    entity_description: BiscuitButtonDescription

    async def async_press(self) -> None:
        key = self.entity_description.command_key
        if key is None:
            await async_stop_scan(self.hass, self._entry)
        else:
            await async_run_command(
                self.hass, self._entry, key, allow_gated=False, caller=Caller(audit.BUTTON)
            )


class BiscuitReleaseButton(_Button):
    """Ends the link for ten minutes."""

    async def async_press(self) -> None:
        await async_release(self.hass, self._entry)
