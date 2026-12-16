"""The app's view of the Biscuits this integration reaches (ADR-0016).

Two WebSocket commands, for the add-on's interface, which connects through the
Supervisor's Core proxy with the token issued to its container:

``biscuit_recon/devices``
    Each loaded Biscuit's identity, link health, scan state and observation
    counts. Nothing the Biscuit observed is included (no ``last_bt`` /
    ``last_ap``), and the proxy is named without its hardware address.

``biscuit_recon/command``
    One of the shared core's three passive device commands (``start_bt_scan``,
    ``start_wifi_scan``, ``stop_scan``). The schema accepts nothing else, so a
    catalogue ``run``, and with it every attack, cannot be expressed here. The
    command is then planned by the core with the master switch and the terms
    acceptance forced off, as the device's buttons are (ADR-0015): if the
    schema ever widened, the planner would still refuse an attack.

Both require a Home Assistant administrator. Through the Supervisor's proxy
the caller is the Supervisor's own user, which is one.

Errors carry a fixed code and a fixed reason, never exception text, so the app
can map them without parsing prose and nothing internal leaks through them.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr

from .const import CONF_ADDRESS, CONF_FIRMWARE, DOMAIN
from .coordinator import BiscuitConnection
from .core.commands import DEVICE_COMMANDS, CommandError, plan

_LOGGER = logging.getLogger(__name__)

TYPE_DEVICES = f"{DOMAIN}/devices"
TYPE_COMMAND = f"{DOMAIN}/command"

# Error codes (``code``) and reasons (``message``) this module answers with.
ERR_REFUSED = "command_refused"
ERR_UNREACHABLE = "unreachable"

# Scan state after each passive command, named as the app's bridge names its own.
_SCAN_STATE = {"start_bt_scan": "bt", "start_wifi_scan": "wifi", "stop_scan": "idle"}

# A proxy's name may carry its hardware address ("cs-1 (AA:BB:...)"); that
# address identifies a device in the operator's home and the app has no use
# for it.
_HARDWARE_ADDRESS = re.compile(
    r"\s*\(?(?<![0-9A-Fa-f:-])[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}(?![0-9A-Fa-f:-])\)?"
)
_MAX_TEXT = 64


def _text(value: object) -> str:
    """A short, address-free label, or ``""``."""
    if not isinstance(value, str):
        return ""
    return _HARDWARE_ADDRESS.sub("", value).strip()[:_MAX_TEXT]


def _device_id(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return devices[0].id if devices else None


def _loaded_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    return [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED
        and isinstance(getattr(entry, "runtime_data", None), BiscuitConnection)
    ]


def device_summary(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any] | None:
    """What the app may know about one Biscuit, or ``None`` without a device."""
    device_id = _device_id(hass, entry)
    if device_id is None:
        return None
    conn: BiscuitConnection = entry.runtime_data
    since = conn.seconds_since_seen()
    return {
        "device_id": device_id,
        "name": _text(entry.title) or "Biscuit",
        "address": str(entry.data.get(CONF_ADDRESS, "")),
        "firmware": _text(entry.data.get(CONF_FIRMWARE)),
        "connected": bool(conn.connected),
        "available": bool(conn.is_available()),
        "connection_path": conn.connection_path
        if conn.connection_path in ("proxy", "local")
        else "unknown",
        "proxy": _text(conn.connection_source),
        "reachability": _text(conn.reachability),
        "seconds_since_seen": round(since, 1) if since is not None else None,
        "scan_state": _text(conn.scan_state) or "idle",
        "counts": {kind: int(conn.counts.get(kind, 0)) for kind in ("bt", "ap", "sta")},
    }


@websocket_api.websocket_command({vol.Required("type"): TYPE_DEVICES})
@websocket_api.require_admin
@callback
def ws_devices(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    devices = [device_summary(hass, entry) for entry in _loaded_entries(hass)]
    connection.send_result(msg["id"], {"devices": [d for d in devices if d is not None]})


def _entry_for_device(hass: HomeAssistant, device_id: str) -> ConfigEntry | None:
    device = dr.async_get(hass).async_get(device_id)
    if device is None:
        return None
    for entry in _loaded_entries(hass):
        if entry.entry_id in device.config_entries:
            return entry
    return None


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_COMMAND,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Required("command"): vol.In(sorted(DEVICE_COMMANDS)),
        vol.Optional("scan_type"): vol.All(str, vol.Length(max=32)),
        vol.Optional("mode"): vol.All(str, vol.Length(max=16)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_command(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry = _entry_for_device(hass, msg["device_id"])
    if entry is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown_device")
        return

    payload: dict[str, Any] = {"command": msg["command"]}
    # "type" is the WebSocket message's own key, so the scan type travels as
    # "scan_type" and is renamed for the planner here.
    if "scan_type" in msg:
        payload["type"] = msg["scan_type"]
    if "mode" in msg:
        payload["mode"] = msg["mode"]
    try:
        # Passive only: the interlocks are forced shut, whatever the options
        # and the acceptance ledger say.
        planned = plan(payload, attacks_enabled=False, terms_accepted=False)
    except CommandError as exc:
        connection.send_error(msg["id"], ERR_REFUSED, str(exc))
        return
    if planned.bucket != "device" or planned.is_attack or not planned.ble_command:
        # Unreachable while the schema holds; kept so a change there cannot
        # turn this into a second way to run the catalogue.
        connection.send_error(msg["id"], ERR_REFUSED, "not_a_device_command")
        return

    conn: BiscuitConnection = entry.runtime_data
    try:
        await conn.async_send(planned.ble_command)
    except Exception as exc:
        # The reason goes to Home Assistant's log, not to the caller.
        _LOGGER.warning(
            "app command %s to %s failed: %s", planned.command, entry.data[CONF_ADDRESS], exc
        )
        connection.send_error(msg["id"], ERR_UNREACHABLE, "send_failed")
        return
    conn.set_scan_state(_SCAN_STATE[planned.command])
    _LOGGER.info("app sent %s to %s", planned.command, entry.data[CONF_ADDRESS])
    connection.send_result(msg["id"], {"sent": planned.command})


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register both commands once per Home Assistant run."""
    flag = f"{DOMAIN}_websocket_registered"
    if hass.data.get(flag):
        return
    websocket_api.async_register_command(hass, ws_devices)
    websocket_api.async_register_command(hass, ws_command)
    hass.data[flag] = True
