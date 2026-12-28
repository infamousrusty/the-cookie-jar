"""Config flow: discover Biscuits via any adapter or ESPHome Bluetooth Proxy.

Because discovery is driven by Home Assistant's Bluetooth integration, a Biscuit
seen by a remote Bluetooth Proxy node shows up here the same as one seen by a
local adapter — no host adapter required.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_ADDRESS,
    CONF_CLAIM_BY_MAC,
    CONF_FIRMWARE,
    CONF_SERIAL,
    DEFAULT_MIN_RSSI,
    DOMAIN,
    ONLY_BOARDS,
    OPT_ATTACKS_ENABLED,
    OPT_KEEP_CONNECTED,
    OPT_MAC_MODE,
    OPT_MIN_RSSI,
    OPT_REGION,
    SERVICE_UUID,
)
from .coordinator import BiscuitUnreachableError, Reachability, async_probe_device
from .core import legal
from .core.onboarding import serials_match, versions_match
from .legacy import async_take_over, old_entries, old_entry
from .legal_store import (
    AcceptanceLedger,
    LedgerError,
    append_audit_line,
    load_terms_text,
    terms_text_matches_anchor,
)

_LOGGER = logging.getLogger(__name__)

# What is left to do about the old integration's files.
GUIDE = (
    "https://github.com/infamousrusty/the-cookie-jar/blob/main/docs/quickstart.md"
    "#coming-from-biscuit-recon"
)

# The entry without a Biscuit, and the choice that leads to it.
BOARDS_TITLE = "Other boards"
NO_BISCUIT = "No Biscuit, only other boards"

_ADDRESS_SEPARATORS = re.compile(r"[:\-.\s]")
_TWELVE_HEX_DIGITS = re.compile(r"[0-9A-Fa-f]{12}")


def canonical_address(value: str) -> str:
    """A typed BLE address in the form Home Assistant's Bluetooth stack keys on.

    Home Assistant stores a MAC address as upper-case, colon-separated octets,
    and both the device lookup and the entry's unique id are exact matches. A
    MAC typed in lower case or with other separators would therefore never be
    found, and could be added a second time beside the discovered device. Text
    that is not a MAC (a CoreBluetooth UUID on a macOS host) is returned
    trimmed and otherwise unchanged.
    """
    text = value.strip()
    digits = _ADDRESS_SEPARATORS.sub("", text)
    if not _TWELVE_HEX_DIGITS.fullmatch(digits):
        return text
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2)).upper()


class BiscuitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up a Biscuit in The Cookie Jar."""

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
        return await self._async_claim_or_take_over()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a Biscuit that Home Assistant knows of, or enter an address.

        The third choice is for whoever has other boards and no Biscuit. The app makes
        it too, by itself, when it is asked to reach one (``ha_devices.py``).
        """
        names = self._known_biscuits()
        if user_input is not None:
            if user_input[CONF_ADDRESS] == ONLY_BOARDS:
                await self.async_set_unique_id(ONLY_BOARDS, raise_on_progress=False)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=BOARDS_TITLE, data={})
            address = canonical_address(user_input[CONF_ADDRESS])
            # Home Assistant has as a rule discovered it too, and asks about it
            # in a dialog of its own. That one is closed when this one is done.
            await self.async_set_unique_id(address, raise_on_progress=False)
            if old_entry(self.hass, address) is None:
                self._abort_if_unique_id_configured()
            self._discovered_address = address
            self._discovered_name = names.get(address, f"Biscuit {address}")
            return await self._async_claim_or_take_over()
        options = [
            SelectOptionDict(value=address, label=f"{name} ({address})")
            for address, name in names.items()
        ]
        if not self._added():
            # Any entry loads the integration, so this one is of use only without another.
            options.append(SelectOptionDict(value=ONLY_BOARDS, label=NO_BISCUIT))
        if not options:
            schema = vol.Schema({vol.Required(CONF_ADDRESS): str})
            return self.async_show_form(step_id="user", data_schema=schema)
        choice = SelectSelector(
            SelectSelectorConfig(
                options=options,
                custom_value=True,  # any other address can still be entered
                mode=SelectSelectorMode.DROPDOWN,
            )
        )
        only = next(iter(names)) if len(names) == 1 else vol.UNDEFINED
        schema = vol.Schema({vol.Required(CONF_ADDRESS, default=only): choice})
        return self.async_show_form(step_id="user", data_schema=schema)

    def _added(self) -> set[str | None]:
        """The addresses of the Biscuits that are in The Cookie Jar."""
        return {entry.unique_id for entry in self._async_current_entries(include_ignore=False)}

    def _known_biscuits(self) -> dict[str, str]:
        """Biscuits that can be added now: address and name.

        First those still in the integration's old form, which are connected
        and therefore not heard, then those that are heard.
        """
        names = {old.unique_id: old.title for old in old_entries(self.hass) if old.unique_id}
        added = self._added()
        for info in async_discovered_service_info(self.hass, connectable=False):
            if SERVICE_UUID in info.service_uuids and info.address not in added:
                names.setdefault(info.address, info.name or "Biscuit")
        return names

    async def _async_claim_or_take_over(self) -> ConfigFlowResult:
        if old_entry(self.hass, self._discovered_address or "") is not None:
            return await self.async_step_take_over()
        return await self.async_step_claim()

    async def async_step_take_over(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """A Biscuit still set up in Biscuit Recon, the integration's old name.

        It was claimed there, so its data and options are taken as they are and
        nothing is asked of the device. A Biscuit accepts one connection, so it
        leaves the old integration first (ADR-0034).
        """
        address = self._discovered_address or ""
        old = old_entry(self.hass, address)
        if old is None:  # deleted while this form was open
            return await self.async_step_claim()
        if address in self._added():
            return await self.async_step_leftover()
        if user_input is None:
            return self.async_show_form(
                step_id="take_over",
                data_schema=vol.Schema({}),
                description_placeholders={"name": old.title, "address": address},
            )
        title, data, options = old.title, dict(old.data), dict(old.options)
        await async_take_over(self.hass, old)
        return self.async_create_entry(
            title=title,
            data=data,
            options=options,
            description="taken_over",
            description_placeholders={"guide": GUIDE},
        )

    async def async_step_leftover(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """A Biscuit in both, because it was added to the old integration again.

        It accepts one connection, so only one of the two can work.
        """
        old = old_entry(self.hass, self._discovered_address or "")
        if old is None:
            return self.async_abort(reason="already_configured")
        if user_input is None:
            return self.async_show_form(
                step_id="leftover",
                data_schema=vol.Schema({}),
                description_placeholders={"name": old.title, "address": old.data[CONF_ADDRESS]},
            )
        await self.hass.config_entries.async_remove(old.entry_id)
        return self.async_abort(reason="leftover_removed")

    async def async_step_claim(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Claim a Biscuit, verified against the device over GATT.

        The BLE MAC is always visible and is the stable identifier (unique_id).
        Setup completes only when the device-reported values match what the user
        entered, verified on connect:

          * Firmware version — always required and verified (a second factor
            that works even when the serial is weak or absent).
          * Serial — verified too, UNLESS the user ticks "claim by MAC" for a
            device with no real serial (it reports "Not provisioned"). That
            opt-in is explicit, never silent.

        Fails closed: cannot connect, or a required value the device does not
        expose, refuses setup rather than adding an unverified device. The three
        ways of not connecting are reported separately because their remedies
        differ: nothing hears the device, only a passive scanner hears it, or a
        connection was attempted and failed. The reason is always logged.
        """
        address = self._discovered_address or ""
        errors: dict[str, str] = {}

        if user_input is not None:
            entered_serial = str(user_input.get(CONF_SERIAL, "")).strip()
            entered_fw = str(user_input.get(CONF_FIRMWARE, "")).strip()
            claim_by_mac = bool(user_input.get(CONF_CLAIM_BY_MAC, False))

            if not entered_fw:
                errors["base"] = "firmware_required"
            elif not claim_by_mac and not entered_serial:
                errors["base"] = "serial_required"
            else:
                probe = None
                try:
                    probe = await async_probe_device(self.hass, address)
                except BiscuitUnreachableError as exc:
                    _LOGGER.warning("Claim refused, nothing to connect through: %s", exc)
                    errors["base"] = (
                        "not_connectable"
                        if exc.reachability is Reachability.PASSIVE_ONLY
                        else "not_seen"
                    )
                except Exception as exc:  # the connection was attempted and failed
                    _LOGGER.warning(
                        "Claim refused, connecting to %s failed: %s: %s",
                        address,
                        type(exc).__name__,
                        exc,
                        exc_info=_LOGGER.isEnabledFor(logging.DEBUG),
                    )
                    errors["base"] = "cannot_connect"

                if probe is not None:
                    if not probe.firmware:
                        errors["base"] = "firmware_unavailable"
                    elif not versions_match(entered_fw, probe.firmware):
                        errors["base"] = "firmware_mismatch"
                    elif not claim_by_mac:
                        if not probe.serial:
                            errors["base"] = "serial_unavailable"
                        elif not serials_match(entered_serial, probe.serial):
                            errors["base"] = "serial_mismatch"

                if probe is not None and not errors:
                    return self.async_create_entry(
                        title=self._discovered_name or "Biscuit",
                        data={
                            CONF_ADDRESS: address,
                            CONF_SERIAL: probe.serial or entered_serial or "",
                            CONF_FIRMWARE: probe.firmware,
                            CONF_CLAIM_BY_MAC: claim_by_mac,
                        },
                    )

        return self.async_show_form(
            step_id="claim",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_FIRMWARE): str,
                    vol.Optional(CONF_SERIAL, default=""): str,
                    vol.Required(CONF_CLAIM_BY_MAC, default=False): bool,
                }
            ),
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

    @classmethod
    @callback
    def async_supports_options_flow(cls, entry: ConfigEntry) -> bool:
        """The entry without a Biscuit has nothing to set. The app tells it by that."""
        return entry.unique_id != ONLY_BOARDS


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

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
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
                vol.Optional(OPT_REGION, default=self._default_region(opts)): vol.In(
                    list(legal.REGIONS)
                ),
                vol.Optional(OPT_MAC_MODE, default=opts.get(OPT_MAC_MODE, "hashed")): vol.In(
                    ["raw", "hashed", "truncated"]
                ),
                vol.Optional(
                    OPT_MIN_RSSI, default=opts.get(OPT_MIN_RSSI, DEFAULT_MIN_RSSI)
                ): vol.All(int, vol.Range(min=-120, max=0)),
                vol.Optional(OPT_KEEP_CONNECTED, default=opts.get(OPT_KEEP_CONNECTED, True)): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

    async def async_step_terms(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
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

                try:
                    await self.hass.async_add_executor_job(_record)
                except LedgerError as exc:
                    # Nothing was recorded, so nothing is armed: the options
                    # are not saved and the form says why.
                    _LOGGER.error("Terms acceptance not recorded: %s", exc)
                    errors["base"] = "ledger_unusable"
                else:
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
