"""Diagnostics download for a Biscuit config entry.

Home Assistant's diagnostics mechanism lets a user download a redacted snapshot
of a device's state to attach to a bug report. Device identifiers (BLE address,
observed MAC/BSSID) and the names observed devices and networks give themselves
are personal data under the UK GDPR, so they are redacted; the health and
interlock state that is actually useful for diagnosis is kept.

Redaction is done twice over. Known keys are redacted by name, and then every
remaining string is searched for anything shaped like a hardware address: a
value such as the name of the scanner that reaches the Biscuit is worth
keeping, and Home Assistant appends the scanner's own address to it.
"""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ADDRESS,
    CONF_CLAIM_BY_MAC,
    CONF_FIRMWARE,
    CONF_MAC_HASH_KEY,
    ONLY_BOARDS,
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
    # What an observed device or network calls itself ("Sam's iPhone").
    "name",
    "ssid",
    # Not included in the snapshot today; listed so that it cannot leak if the
    # entry's data is ever added to it.
    CONF_MAC_HASH_KEY,
    ONLY_BOARDS,
}

# Six octets separated by colons or hyphens, not part of a longer hex run.
_HARDWARE_ADDRESS = re.compile(
    r"(?<![0-9A-Fa-f:-])[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}(?![0-9A-Fa-f:-])"
)


def _scrub_addresses(value: Any) -> Any:
    """Replace every hardware address inside any string of ``value``."""
    if isinstance(value, str):
        return _HARDWARE_ADDRESS.sub(REDACTED, value)
    if isinstance(value, dict):
        return {key: _scrub_addresses(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub_addresses(item) for item in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    if entry.unique_id == ONLY_BOARDS:
        return {"entry": {"state": entry.state.value, "version": entry.version}}
    # None while the entry is not loaded: Home Assistant offers the download all the same.
    conn: BiscuitConnection | None = getattr(entry, "runtime_data", None)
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
            "state": entry.state.value,
            "options": dict(entry.options),
            "version": entry.version,
        },
        "onboarding": {
            "firmware": entry.data.get(CONF_FIRMWARE),
            "claim_by_mac": bool(entry.data.get(CONF_CLAIM_BY_MAC, False)),
        },
        "health": conn.health_snapshot() if conn else None,
        "interlock": {
            "attacks_enabled": bool(entry.options.get(OPT_ATTACKS_ENABLED, False)),
            "region": region,
            "terms_version": variant.version,
            "terms_accepted": terms_accepted,
            "acceptance_ledger_intact": ledger_intact,
        },
        "last_bt": conn.last_bt if conn else None,
        "last_ap": conn.last_ap if conn else None,
    }
    return _scrub_addresses(async_redact_data(data, TO_REDACT))
