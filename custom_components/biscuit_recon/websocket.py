"""The app's view of the Biscuits this integration reaches (ADR-0016).

Two WebSocket commands, for the add-on's interface, which connects through the
Supervisor's Core proxy with the token issued to its container:

``biscuit_recon/devices``
    Each loaded Biscuit's identity, link health, scan state, observation counts
    and whether its attack master switch is on. Nothing the Biscuit observed is
    included (no ``last_bt`` / ``last_ap``), and the proxy is named without its
    hardware address.

``biscuit_recon/command``
    Run one catalogue command on a Biscuit, by ``key``, with optional ``args``
    and ``confirm`` — the same surface as the ``biscuit_recon.run_command``
    action. The command goes through the integration's own
    ``async_run_command``, so the three offensive-command interlocks hold
    exactly as they do for the action: an attack needs the first-run terms
    acceptance, the ``attacks_enabled`` master switch and a ``confirm`` that
    echoes the key, and every attempt is audited (ADR-0005/0011/0015). The app
    is a second admin surface on the same machine, not a second, weaker path:
    full control, same gates.

Both commands require a Home Assistant administrator. Through the Supervisor's
proxy the caller is the Supervisor's own user, which is one.

Refusals carry a fixed code and the shared core's own refusal token (a safe
snake_case string such as ``terms_not_accepted``), never exception text, so the
app maps them without parsing prose and nothing internal leaks.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import CONF_ADDRESS, CONF_FIRMWARE, DOMAIN, OPT_ATTACKS_ENABLED
from .coordinator import BiscuitConnection

_LOGGER = logging.getLogger(__name__)

TYPE_DEVICES = f"{DOMAIN}/devices"
TYPE_COMMAND = f"{DOMAIN}/command"

# Error codes (``code``) this module answers with.
ERR_REFUSED = "command_refused"
ERR_UNREACHABLE = "unreachable"

# ``async_run_command`` wraps a refusal as "command refused: <token>" and a
# send failure as "could not send <cmd> to the Biscuit: <exc>". Only the first
# carries a token that is safe to pass on; the second may hold exception text.
_REFUSED_PREFIX = "command refused: "
_SAFE_TOKEN = re.compile(r"[a-z_]{1,48}")

# A proxy's name may carry its hardware address ("cs-1 (AA:BB:...)"); that
# address identifies a device in the operator's home and the app has no use
# for it.
_HARDWARE_ADDRESS = re.compile(
    r"\s*\(?(?<![0-9A-Fa-f:-])[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}(?![0-9A-Fa-f:-])\)?"
)
_MAX_TEXT = 64
# Bounds on what the app may send. The shared core validates again and is the
# authority; these only keep an oversize message off the wire.
_MAX_KEY = 64
_MAX_ARGS = 480
_MAX_CONFIRM = 64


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
        # The attack master switch for this Biscuit. The app offers the attack
        # controls only when it is on; the terms acceptance and the per-command
        # confirm are enforced by async_run_command when one is pressed.
        "attacks_enabled": bool(entry.options.get(OPT_ATTACKS_ENABLED, False)),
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


def _refusal(exc: HomeAssistantError) -> tuple[str, str]:
    """Map an ``async_run_command`` error to a fixed code and a safe reason.

    A refusal carries the shared core's own token (``terms_not_accepted`` …),
    which is safe to show. Anything else — a send failure above all — becomes a
    generic unreachable, never echoing the exception text.
    """
    message = str(exc)
    if message.startswith(_REFUSED_PREFIX):
        token = message[len(_REFUSED_PREFIX) :]
        return ERR_REFUSED, token if _SAFE_TOKEN.fullmatch(token) else "refused"
    return ERR_UNREACHABLE, "send_failed"


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_COMMAND,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Required("key"): vol.All(str, vol.Length(min=1, max=_MAX_KEY)),
        vol.Optional("args", default=""): vol.All(str, vol.Length(max=_MAX_ARGS)),
        vol.Optional("confirm", default=""): vol.All(str, vol.Length(max=_MAX_CONFIRM)),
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

    # The one gated path, the same the run_command action uses. allow_gated
    # stays at its default True: an attack is let through only with the terms
    # accepted, the master switch on and a confirm that echoes the key, and
    # every attempt is audited. Imported here, not at module load, to avoid a
    # cycle with __init__.
    from . import async_run_command

    try:
        await async_run_command(hass, entry, msg["key"], args=msg["args"], confirm=msg["confirm"])
    except HomeAssistantError as exc:
        code, reason = _refusal(exc)
        connection.send_error(msg["id"], code, reason)
        return
    connection.send_result(msg["id"], {"sent": msg["key"]})


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register both commands once per Home Assistant run."""
    flag = f"{DOMAIN}_websocket_registered"
    if hass.data.get(flag):
        return
    websocket_api.async_register_command(hass, ws_devices)
    websocket_api.async_register_command(hass, ws_command)
    hass.data[flag] = True
