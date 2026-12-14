"""Diagnostics download for a Biscuit config entry.

Home Assistant's diagnostics mechanism lets a user download a redacted snapshot
of a device's state to attach to a bug report. Device identifiers (BLE address,
observed MAC/BSSID) are personal data under the UK GDPR, so they are redacted;
the health and interlock state that is actually useful for diagnosis is kept.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ADDRESS,
    CONF_CLAIM_BY_MAC,
    CONF_FIRMWARE,
    CONF_MAC_HASH_KEY,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from .coordinator import BiscuitConnection
from .core import legal
from .legal_store import AcceptanceLedger

# Keys whose values can single out a device/person and must be redacted.
TO_REDACT = {
    CONF_ADDRESS,
    "address",
    "id",
    "bssid",
    "mac",
    "source",
    "accepted_by",
    "serial",
    # Not included in the snapshot today; listed so that it cannot leak if the
    # entry's data is ever added to it.
    CONF_MAC_HASH_KEY,
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    conn: BiscuitConnection = entry.runtime_data
    address = entry.data[CONF_ADDRESS]

    region = legal.normalise_region(
        entry.options.get(OPT_REGION) or getattr(hass.config, "country", None)
    )
    variant = legal.variant_for(region)
    ledger = AcceptanceLedger(hass.config.config_dir)
    terms_accepted = await hass.async_add_executor_job(ledger.is_accepted, address, region)
    ledger_intact = await hass.async_add_executor_job(ledger.verify)

    data = {
        "entry": {
            "options": dict(entry.options),
            "version": entry.version,
        },
        "onboarding": {
            "firmware": entry.data.get(CONF_FIRMWARE),
            "claim_by_mac": bool(entry.data.get(CONF_CLAIM_BY_MAC, False)),
        },
        "health": conn.health_snapshot(),
        "interlock": {
            "attacks_enabled": bool(entry.options.get(OPT_ATTACKS_ENABLED, False)),
            "region": region,
            "terms_version": variant.version,
            "terms_accepted": terms_accepted,
            "acceptance_ledger_intact": ledger_intact,
        },
        "last_bt": conn.last_bt,
        "last_ap": conn.last_ap,
    }
    return async_redact_data(data, TO_REDACT)
