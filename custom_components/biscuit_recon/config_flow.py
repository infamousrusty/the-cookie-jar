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
    CONF_SERIAL,
    DEFAULT_MIN_RSSI,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_MAC_MODE,
    OPT_MIN_RSSI,
    OPT_REGION,
)
from .coordinator import SerialUnavailable, async_read_serial
from .core import legal
from .core.onboarding import serials_match
from .legal_store import (
    AcceptanceLedger,
    append_audit_line,
    load_terms_text,
    terms_text_matches_anchor,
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
        """Handle a Biscuit discovered over Bluetooth (adapter or proxy).

        Discovery can surface any in-range Biscuit, but adding one is a
        *claim*: the user must enter its serial, which is verified against the
        device before setup completes (see async_step_claim).
        """
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovered_address = discovery_info.address
        self._discovered_name = discovery_info.name or "Biscuit"
        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_claim()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manual entry by BLE address (for a known device)."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip()
            await self.async_set_unique_id(address)
            self._abort_if_unique_id_configured()
            self._discovered_address = address
            self._discovered_name = f"Biscuit {address}"
            return await self.async_step_claim()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): str}),
        )

    async def async_step_claim(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Claim a Biscuit by its serial.

        The BLE MAC is always visible and is the stable identifier (unique_id);
        the serial is the claim secret. We connect, read the serial the device
        exposes over GATT, and only complete setup if it matches what the user
        entered. Fails closed: if we cannot connect or read a serial, setup is
        refused rather than letting an unverified device be added.
        """
        address = self._discovered_address or ""
        errors: dict[str, str] = {}

        if user_input is not None:
            entered = str(user_input.get(CONF_SERIAL, "")).strip()
            if not entered:
                errors["base"] = "serial_required"
            else:
                try:
                    device_serial = await async_read_serial(self.hass, address)
                except SerialUnavailable:
                    errors["base"] = "serial_unavailable"
                except Exception:  # noqa: BLE001 - connection/transport issues
                    errors["base"] = "cannot_connect"
                else:
                    if serials_match(entered, device_serial):
                        return self.async_create_entry(
                            title=self._discovered_name or "Biscuit",
                            data={CONF_ADDRESS: address, CONF_SERIAL: device_serial},
                        )
                    errors["base"] = "serial_mismatch"

        return self.async_show_form(
            step_id="claim",
            data_schema=vol.Schema({vol.Required(CONF_SERIAL): str}),
            errors=errors,
            description_placeholders={
                "name": self._discovered_name or "Biscuit",
                "address": address,
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return BiscuitOptionsFlow()


class BiscuitOptionsFlow(OptionsFlow):
    """Options flow with the first-run legal interlock gating attacks.

    The master switch (attacks_enabled) cannot be armed until the region's terms
    of use have been accepted for this device — enforcing the legal interlock at
    the *configuration* phase. Enabling attacks without a current acceptance on
    record routes the user through a mandatory terms step; the per-invocation
    confirm still applies at command time regardless.
    """

    def __init__(self) -> None:
        self._pending: dict[str, Any] = {}

    def _default_region(self, opts) -> str:
        if opts.get(OPT_REGION):
            return legal.normalise_region(opts[OPT_REGION])
        country = getattr(self.hass.config, "country", None)
        return legal.normalise_region(country)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        opts = self.config_entry.options
        if user_input is not None:
            user_input[OPT_REGION] = legal.normalise_region(user_input.get(OPT_REGION))
            self._pending = user_input
            if user_input.get(OPT_ATTACKS_ENABLED):
                device_id = self.config_entry.data[CONF_ADDRESS]
                region = user_input[OPT_REGION]
                ledger = AcceptanceLedger(self.hass.config.config_dir)
                accepted = await self.hass.async_add_executor_job(
                    ledger.is_accepted, device_id, region
                )
                if not accepted:
                    return await self.async_step_terms()
            return self.async_create_entry(title="", data=user_input)

        schema = vol.Schema(
            {
                vol.Optional(
                    OPT_ATTACKS_ENABLED,
                    default=opts.get(OPT_ATTACKS_ENABLED, False),
                ): bool,
                vol.Optional(
                    OPT_REGION, default=self._default_region(opts)
                ): vol.In(list(legal.REGIONS)),
                vol.Optional(
                    OPT_MAC_MODE, default=opts.get(OPT_MAC_MODE, "hashed")
                ): vol.In(["raw", "hashed", "truncated"]),
                vol.Optional(
                    OPT_MIN_RSSI, default=opts.get(OPT_MIN_RSSI, DEFAULT_MIN_RSSI)
                ): vol.All(int, vol.Range(min=-120, max=0)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_terms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        region = self._pending.get(OPT_REGION, "international")
        variant = legal.variant_for(region)
        device_id = self.config_entry.data[CONF_ADDRESS]
        errors: dict[str, str] = {}

        if user_input is not None:
            accepted_by = str(user_input.get("accepted_by", "")).strip()
            if not user_input.get("accept"):
                errors["base"] = "must_accept"
            elif not accepted_by:
                errors["accepted_by"] = "accepted_by_required"
            elif not terms_text_matches_anchor(region):
                errors["base"] = "terms_hash_mismatch"
            else:
                ledger = AcceptanceLedger(self.hass.config.config_dir)

                def _record() -> dict:
                    entry = ledger.record(
                        device_id=device_id, region=region, accepted_by=accepted_by
                    )
                    append_audit_line(self.hass.config.config_dir, entry)
                    return entry

                await self.hass.async_add_executor_job(_record)
                return self.async_create_entry(title="", data=self._pending)

        terms_text = await self.hass.async_add_executor_job(load_terms_text, region)
        schema = vol.Schema(
            {
                vol.Required("accepted_by"): str,
                vol.Required("accept", default=False): bool,
            }
        )
        return self.async_show_form(
            step_id="terms",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "region": legal.REGIONS.get(region, region),
                "version": str(variant.version),
                "device": device_id,
                "terms": terms_text,
            },
        )
