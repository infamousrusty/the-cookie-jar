"""The app's view of the Biscuits this integration reaches (ADR-0016).

WebSocket commands for the add-on's interface, which connects through the
Supervisor's Core proxy:

``the_cookie_jar/devices``
    Each loaded Biscuit's identity, link health, scan state, observation counts
    and whether its attack master switch is on. Nothing the Biscuit observed is
    included, and the proxy is named without its hardware address. What it said
    went wrong last is, in its own words with addresses replaced. The answer
    says which version of these commands the integration speaks, and the app says
    its own (``core/handshake.py``). When the two are too far apart, Home
    Assistant shows a repair issue that names the one to update.

``the_cookie_jar/command``
    Run one catalogue command on a Biscuit, by ``key``, with optional ``args``
    and ``confirm`` — the same surface as the ``the_cookie_jar.run_command``
    action. The command goes through the integration's own
    ``async_run_command``, so the three offensive-command interlocks hold
    exactly as they do for the action: an attack needs the first-run terms
    acceptance, the ``attacks_enabled`` master switch and a ``confirm`` that
    echoes the key, and every attempt is audited (ADR-0005/0011/0015). The app
    is a second admin surface on the same machine, not a second, weaker path:
    full control, same gates.

``the_cookie_jar/observations``, ``the_cookie_jar/observations/clear``
    The devices one Biscuit has heard lately, for the app's live list, and
    emptying that list (ADR-0028). They hold what the Biscuit observed: one
    entry for each device, in memory only and dropped half an hour after the
    device was last heard. Bluetooth devices and Wi-Fi clients are named as the
    entry's MAC privacy option says, exactly as the entities are.

``the_cookie_jar/capture/start``, ``status``, ``fetch``, ``stop``, ``clear``
    A short window on the raw lines between Home Assistant and one Biscuit, for
    decoder development (ADR-0027). These lines do hold what the Biscuit
    observed. They are kept in memory only, within fixed limits of time, lines
    and bytes, and are dropped soon after the window ends; opening, stopping
    and clearing a window is audited.

Every command requires a Home Assistant administrator. Through the Supervisor's
proxy the caller is the Supervisor's own user, which is one. So the app says with
a command and with a capture who asked for it on its page (``user``). That user
has to be an administrator as well, and is the one on record.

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
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import async_get_loaded_integration

from .capture import DEFAULT_LINES, DEFAULT_SECONDS, FETCH_LIMIT, CaptureBusy
from .const import CONF_ADDRESS, CONF_FIRMWARE, DOMAIN, OPT_ATTACKS_ENABLED
from .coordinator import BiscuitConnection
from .core import audit, handshake
from .core.audit import Caller
from .core.scans import TOPIC_IDS
from .entity import entry_for_device

_LOGGER = logging.getLogger(__name__)

TYPE_DEVICES = f"{DOMAIN}/devices"
TYPE_COMMAND = f"{DOMAIN}/command"
TYPE_OBSERVATIONS = f"{DOMAIN}/observations"
TYPE_OBSERVATIONS_CLEAR = f"{DOMAIN}/observations/clear"
TYPE_CAPTURE_START = f"{DOMAIN}/capture/start"
TYPE_CAPTURE_STATUS = f"{DOMAIN}/capture/status"
TYPE_CAPTURE_FETCH = f"{DOMAIN}/capture/fetch"
TYPE_CAPTURE_STOP = f"{DOMAIN}/capture/stop"
TYPE_CAPTURE_CLEAR = f"{DOMAIN}/capture/clear"

# The repair issue for an app this integration was not made for, and where the
# two are described.
ISSUE_APP = "app_version"
_ABOUT = "https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md"

_API = vol.All(int, vol.Range(min=1, max=9999))
# The id of a user of this Home Assistant.
_USER = vol.All(str, vol.Match(r"[0-9a-f]{32}\Z"))

# Error codes (``code``) this module answers with.
ERR_REFUSED = "command_refused"
# Why, beside the core's own reasons.
ADMIN_REQUIRED = "admin_required"
ERR_UNREACHABLE = "unreachable"
ERR_BUSY = "already_running"

# ``async_run_command`` wraps a refusal as "command refused: <token>" and a
# send failure as "could not send <cmd> to the Biscuit: <exc>". Only the first
# carries a token that is safe to pass on; the second may hold exception text.
_REFUSED_PREFIX = "command refused: "
_SAFE_TOKEN = re.compile(r"[a-z_]{1,48}")

# A proxy's name may carry its hardware address ("cs-1 (AA:BB:...)"); that
# address identifies a device in the operator's home and the app has no use
# for it.
_HARDWARE_ADDRESS = re.compile(
    r"\s*\(?(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5,}(?![0-9A-Fa-f])\)?"
)
_MAX_TEXT = 64
# Bounds on what the app may send. The shared core validates again and is the
# authority; these only keep an oversize message off the wire.
_MAX_KEY = 64
_MAX_CONFIRM = 64
# Devices in one answer. An entry is at most about 800 bytes of JSON, so an
# answer this long always fits in the 256 KiB the app accepts.
OBSERVATIONS_LIMIT = 300


def _text(value: object) -> str:
    """A short, address-free label, or ``""``."""
    if not isinstance(value, str):
        return ""
    return _HARDWARE_ADDRESS.sub("", value).strip()[:_MAX_TEXT]


def _caller(connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> Caller:
    """Who asks. The app signs in as the Supervisor, a system user, and names the person.

    Anybody else is who they signed in as, whatever they say.
    """
    user = connection.user
    return Caller(audit.PROXIED, msg.get("user") if user.system_generated else user.id)


async def _async_is_admin(hass: HomeAssistant, user_id: str) -> bool:
    user = await hass.auth.async_get_user(user_id)
    return user is not None and user.is_admin


async def _async_note_capture(
    hass: HomeAssistant,
    caller: Caller,
    entry: ConfigEntry,
    what: str,
    event: str,
    detail: str,
) -> None:
    """Put on record what is done with a capture window, like the commands."""
    from . import _async_audit

    record = audit.record(
        event,
        f"capture.{what}",
        "capture",
        caller,
        device=entry.data[CONF_ADDRESS],
        detail=detail,
    )
    await _async_audit(hass, record)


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


def _scan_details(conn: BiscuitConnection) -> dict[str, Any]:
    return {
        # False until it has been told what to do over this connection, and when
        # it rejected that: "idle" then does not mean that somebody stopped it.
        "scan_known": conn.scan.known,
        # What somebody last wanted of it (``ScanState.told``), also when it is
        # not connected now: the app's turns are not to undo a Stop.
        "scan_told": conn.scan.told,
        # Why the last command came to nothing, when the Biscuit said so.
        "problem": _text(conn.problem),
    }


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
        # For how long it is still left to the phone app, or whoever wants it.
        "released_for": round(conn.released_for),
        "pending": conn.pending,
        "health": dict(conn.health),
        "scan_state": _text(conn.scan.key) or "idle",
        **_scan_details(conn),
        "counts": {kind: int(conn.counts.get(kind, 0)) for kind in ("bt", "ap", "sta")},
        # The attack master switch for this Biscuit. The app offers the attack
        # controls only when it is on; the terms acceptance and the per-command
        # confirm are enforced by async_run_command when one is pressed.
        "attacks_enabled": bool(entry.options.get(OPT_ATTACKS_ENABLED, False)),
        # What this version can listen for and understands the results of. The
        # app may be newer, and offers no more than this.
        "topics": sorted(TOPIC_IDS),
    }


@callback
def _judge_app(hass: HomeAssistant, api: int, oldest: int, app: str, integration: str) -> None:
    """Have Home Assistant say when the app is not of an age with this integration."""
    fit = handshake.fits(api, oldest)
    if fit == handshake.FITS:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_APP)
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        ISSUE_APP,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="app_older" if fit == handshake.OLDER else "app_newer",
        translation_placeholders={"app": app or "?", "integration": integration},
        learn_more_url=_ABOUT,
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_DEVICES,
        # Which version of these commands the app speaks, the oldest it works
        # with, and its own.
        vol.Inclusive("api", "app"): _API,
        vol.Inclusive("oldest", "app"): _API,
        vol.Optional("version", default=""): vol.All(str, vol.Length(max=_MAX_TEXT)),
    }
)
@websocket_api.require_admin
@callback
def ws_devices(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    version = str(async_get_loaded_integration(hass, DOMAIN).version)
    if "api" in msg:
        _judge_app(hass, msg["api"], msg["oldest"], _text(msg["version"]), version)
    devices = [device_summary(hass, entry) for entry in _loaded_entries(hass)]
    connection.send_result(
        msg["id"],
        {
            "api": handshake.API,
            "oldest": handshake.API_OLDEST,
            "version": version,
            "devices": [d for d in devices if d is not None],
        },
    )


def _entry_for_device(hass: HomeAssistant, device_id: str) -> ConfigEntry | None:
    entry = entry_for_device(hass, device_id)
    return entry if entry in _loaded_entries(hass) else None


def _refusal(exc: HomeAssistantError) -> tuple[str, str]:
    """Map an ``async_run_command`` error to a fixed code and a safe reason.

    A refusal carries the shared core's own token (``terms_not_accepted`` …),
    which is safe to show. Anything else — a send failure above all — becomes a
    generic unreachable, never echoing the exception text.
    """
    if isinstance(exc, Unauthorized):
        return ERR_REFUSED, ADMIN_REQUIRED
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
        # How long they may be is decided with the rest of the command: Home Assistant
        # quotes what does not fit here in its log, and there can be a password in it.
        vol.Optional("args", default=""): str,
        vol.Optional("confirm", default=""): vol.All(str, vol.Length(max=_MAX_CONFIRM)),
        vol.Optional("user"): _USER,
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
    from . import async_check_caller, async_run_command

    caller = _caller(connection, msg)
    try:
        await async_check_caller(hass, entry, msg["key"], caller, connection.context(msg))
        await async_run_command(
            hass,
            entry,
            msg["key"],
            args=msg["args"],
            confirm=msg["confirm"],
            caller=caller,
        )
    except HomeAssistantError as exc:
        code, reason = _refusal(exc)
        connection.send_error(msg["id"], code, reason)
        return
    connection.send_result(msg["id"], {"sent": msg["key"]})


# -- what a Biscuit has heard lately (ADR-0028) ---------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_OBSERVATIONS,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("limit", default=OBSERVATIONS_LIMIT): vol.All(
            int, vol.Range(min=1, max=OBSERVATIONS_LIMIT)
        ),
    }
)
@websocket_api.require_admin
@callback
def ws_observations(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry = _entry_for_device(hass, msg["device_id"])
    if entry is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown_device")
        return
    conn: BiscuitConnection = entry.runtime_data
    connection.send_result(
        msg["id"],
        {
            **conn.heard.snapshot(msg["limit"]),
            "connected": bool(conn.connected),
            "scan_state": _text(conn.scan.key) or "idle",
            **_scan_details(conn),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_OBSERVATIONS_CLEAR,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
    }
)
@websocket_api.require_admin
@callback
def ws_observations_clear(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry = _entry_for_device(hass, msg["device_id"])
    if entry is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown_device")
        return
    entry.runtime_data.heard.clear()
    connection.send_result(msg["id"], {"cleared": True})


# -- diagnostic line capture (ADR-0027) ---------------------------------------
#
# A bounded, admin-gated raw-line tap for the add-on's capture tool. The
# integration holds the lines in memory only and enforces the window's caps
# (seconds, lines, bytes) whatever the caller sends; the add-on redacts every
# line before an operator may review or download it. Every start, stop and clear
# and the first read of a window are written to the same audit log as a
# run_command, so a capture leaves a record.


def _conn_for_capture(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> tuple[ConfigEntry, BiscuitConnection] | None:
    """Resolve a capture message to its entry and connection, or send an error."""
    entry = _entry_for_device(hass, msg["device_id"])
    if entry is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown_device")
        return None
    return entry, entry.runtime_data


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_CAPTURE_START,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("seconds", default=DEFAULT_SECONDS): vol.All(int, vol.Range(min=1)),
        vol.Optional("lines", default=DEFAULT_LINES): vol.All(int, vol.Range(min=1)),
        vol.Optional("user"): _USER,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_capture_start(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    found = _conn_for_capture(hass, connection, msg)
    if found is None:
        return
    entry, conn = found
    caller = _caller(connection, msg)
    allowed = caller.user is None or await _async_is_admin(hass, caller.user)
    # On record before the window opens, like the commands.
    if not allowed:
        event, detail = audit.REFUSED, ADMIN_REQUIRED
    elif conn.capture.running:
        event, detail = audit.REFUSED, ERR_BUSY
    else:
        event, detail = audit.DONE, f"seconds={msg['seconds']} lines={msg['lines']}"
    await _async_note_capture(hass, caller, entry, "start", event, detail)
    if not allowed:
        connection.send_error(msg["id"], ERR_REFUSED, ADMIN_REQUIRED)
        return
    if _entry_for_device(hass, msg["device_id"]) is not entry or entry.runtime_data is not conn:
        # Unloaded meanwhile: nothing would close a window opened on it now.
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown_device")
        return
    try:
        status = conn.capture.start(seconds=msg["seconds"], lines=msg["lines"])
    except CaptureBusy:
        connection.send_error(msg["id"], ERR_BUSY, "a capture is already running")
        return
    connection.send_result(msg["id"], status)


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_CAPTURE_STATUS,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
    }
)
@websocket_api.require_admin
@callback
def ws_capture_status(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    found = _conn_for_capture(hass, connection, msg)
    if found is None:
        return
    _entry, conn = found
    connection.send_result(msg["id"], conn.capture.status())


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_CAPTURE_FETCH,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("since", default=0): vol.All(int, vol.Range(min=0)),
        vol.Optional("limit", default=FETCH_LIMIT): vol.All(int, vol.Range(min=1, max=FETCH_LIMIT)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_capture_fetch(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    found = _conn_for_capture(hass, connection, msg)
    if found is None:
        return
    entry, conn = found
    if conn.capture.first_read():
        await _async_note_capture(
            hass, _caller(connection, msg), entry, "read", audit.DONE, "first read of this window"
        )
    connection.send_result(msg["id"], conn.capture.fetch(msg["since"], msg["limit"]))


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_CAPTURE_STOP,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_capture_stop(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    found = _conn_for_capture(hass, connection, msg)
    if found is None:
        return
    entry, conn = found
    status = conn.capture.stop()
    detail = (
        f"lines={status['lines']} bytes={status['bytes']} "
        f"truncated={status['truncated']} reason={status['reason']}"
    )
    await _async_note_capture(hass, _caller(connection, msg), entry, "stop", audit.DONE, detail)
    connection.send_result(msg["id"], status)


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_CAPTURE_CLEAR,
        vol.Required("device_id"): vol.All(str, vol.Length(min=1, max=64)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_capture_clear(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    found = _conn_for_capture(hass, connection, msg)
    if found is None:
        return
    entry, conn = found
    ended = conn.capture.status()  # how a window nobody stopped came to its end
    status = conn.capture.clear()
    detail = f"dropped lines={ended['lines']} reason={ended['reason']}"
    await _async_note_capture(hass, _caller(connection, msg), entry, "clear", audit.DONE, detail)
    connection.send_result(msg["id"], status)


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register every command."""
    websocket_api.async_register_command(hass, ws_devices)
    websocket_api.async_register_command(hass, ws_command)
    websocket_api.async_register_command(hass, ws_observations)
    websocket_api.async_register_command(hass, ws_observations_clear)
    websocket_api.async_register_command(hass, ws_capture_start)
    websocket_api.async_register_command(hass, ws_capture_status)
    websocket_api.async_register_command(hass, ws_capture_fetch)
    websocket_api.async_register_command(hass, ws_capture_stop)
    websocket_api.async_register_command(hass, ws_capture_clear)
