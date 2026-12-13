"""Config flow: discover Biscuits via any adapter or ESPHome Bluetooth Proxy.

Because discovery is driven by Home Assistant's Bluetooth integration, a Biscuit
seen by a remote Bluetooth Proxy node shows up here the same as one seen by a
local adapter — no host adapter required.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback

from .const import (
    CONF_ADDRESS,
    DEFAULT_MIN_RSSI,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_MAC_MODE,
    OPT_MIN_RSSI,
    SERVICE_UUID,
)


class BiscuitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Biscuit Recon."""

    VERSION = 1

    def __init__(self) -> None:
        self._discovered_address: str | None = None
        self._discovered_name: str | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a Biscuit discovered over Bluetooth (adapter or proxy)."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovered_address = discovery_info.address
        self._discovered_name = discovery_info.name or "Biscuit"
        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                title=self._discovered_name or "Biscuit",
                data={CONF_ADDRESS: self._discovered_address},
            )
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={
                "name": self._discovered_name or "Biscuit",
                "address": self._discovered_address or "",
            },
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manual entry by BLE address (for a known device)."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip()
            await self.async_set_unique_id(address)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"Biscuit {address}", data={CONF_ADDRESS: address}
            )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): str}),
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return BiscuitOptionsFlow()


class BiscuitOptionsFlow(OptionsFlow):
    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    OPT_ATTACKS_ENABLED,
                    default=opts.get(OPT_ATTACKS_ENABLED, False),
                ): bool,
                vol.Optional(
                    OPT_MAC_MODE, default=opts.get(OPT_MAC_MODE, "hashed")
                ): vol.In(["raw", "hashed", "truncated"]),
                vol.Optional(
                    OPT_MIN_RSSI, default=opts.get(OPT_MIN_RSSI, DEFAULT_MIN_RSSI)
                ): vol.All(int, vol.Range(min=-120, max=0)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
