"""The Cookie Jar's Home Assistant half: Biscuits over HA Bluetooth, entities, actions.

Works with ESPHome Bluetooth Proxy nodes and/or a local adapter; the HA host does
NOT need its own Bluetooth adapter. Commands reuse the project's shared, tested
core (vendored under ./core/), including the attack gating and audit logging.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import EVENT_FLOW_DISCOVERED, ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Context, Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
    UnknownUser,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .boards import async_register as _async_register_boards
from .const import (
    AUDIT_LOG_FILENAME,
    CONF_ADDRESS,
    CONF_MAC_HASH_KEY,
    DEFAULT_MIN_RSSI,
    DOMAIN,
    ONLY_BOARDS,
    OPT_ATTACKS_ENABLED,
    OPT_KEEP_CONNECTED,
    OPT_MAC_MODE,
    OPT_MIN_RSSI,
    OPT_REGION,
)
from .coordinator import BiscuitConnection, CalledOffError
from .core import audit, legal
from .core.audit import AuditLog, Caller
from .core.catalogue import BT_SCAN_TYPES, INDEX
from .core.commands import CommandError, catalogue_entry, plan
from .core.heard import EXPIRE_EVERY_SECONDS
from .core.identity import MacMode, generate_key_hex, key_from_hex
from .core.scan_state import ScanState
from .core.stops import OwedStops
from .entity import entry_for_device
from .legacy import async_adopt, async_close_old_discoveries
from .legal_store import AcceptanceLedger
from .websocket import async_register as _async_register_websocket

_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON]

# ``ScanState.told`` by entry id, for while an entry is loaded anew, which saving
# its options does: a Stop from just before that must not be forgotten.
_TOLD: HassKey[dict[str, ScanState]] = HassKey(f"{DOMAIN}_told")
# The same for a stop that could not be delivered then.
_OWED: HassKey[dict[str, OwedStops]] = HassKey(f"{DOMAIN}_owed")
_AUDIT: HassKey[AuditLog] = HassKey(f"{DOMAIN}_audit")
# How often each entry's Biscuit was asked to stop. An attack that was still waiting
# then is no longer wanted.
_STOPS: HassKey[Counter[str]] = HassKey(f"{DOMAIN}_stops")


def _entry_region(hass: HomeAssistant, entry: ConfigEntry) -> str:
    region = entry.options.get(OPT_REGION)
    if region:
        return legal.normalise_region(region)
    return legal.normalise_region(getattr(hass.config, "country", None))


SERVICE_RUN = "run_command"
SERVICE_STOP = "stop_scan"
SERVICE_SCAN_BT = "start_bt_scan"

RUN_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Required("key"): cv.string,
        vol.Optional("args", default=""): cv.string,
        vol.Optional("confirm", default=""): cv.string,
    }
)
STOP_SCHEMA = vol.Schema({vol.Required("device_id"): cv.string})
# A friendly, passive front door for the documented Bluetooth scan targets
# (sniffbt, one of BT_SCAN_TYPES). It runs through the same validated path as
# run_command; the type is checked against the catalogue.
SCAN_BT_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Optional("type", default="all"): vol.In(sorted(BT_SCAN_TYPES)),
    }
)


def _mac_hash_key(hass: HomeAssistant, entry: ConfigEntry) -> bytes:
    """Return this entry's secret for the hashed MAC mode, creating it once.

    The key is per config entry (per Biscuit), generated from the system
    CSPRNG and kept in the entry's data, which Home Assistant persists in its
    own storage. It is never offered in a form, logged or put in diagnostics.
    Removing and re-adding the device creates a new key, which breaks
    linkability with earlier pseudonyms (the documented way to rotate).

    Before this existed the connection was built without a key, so in the
    default hashed mode every Bluetooth observation raised inside the notify
    callback and none was ever counted.
    """
    stored = entry.data.get(CONF_MAC_HASH_KEY)
    key = key_from_hex(stored)
    if key is not None:
        return key
    if stored is not None:
        _LOGGER.warning(
            "stored MAC hash key for %s is unusable; a new one was generated, so "
            "earlier pseudonyms no longer match",
            entry.title,
        )
    key_hex = generate_key_hex()
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_MAC_HASH_KEY: key_hex})
    return bytes.fromhex(key_hex)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Offer the actions, and the app's commands (ADR-0016), whether a Biscuit is loaded or not.

    An automation that uses one can then be checked, and says what is wrong when it
    runs while no Biscuit is.
    """
    _async_register_services(hass)
    _async_register_websocket(hass)
    # And links to boards with another firmware (ADR-0070).
    _async_register_boards(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set one Biscuit up. It need not be there: the link comes when it is heard (ADR-0038)."""
    if entry.unique_id == ONLY_BOARDS:
        return True  # it is there so that ``async_setup`` ran
    address = entry.data[CONF_ADDRESS]
    conn = BiscuitConnection(
        hass,
        address,
        mac_mode=MacMode(entry.options.get(OPT_MAC_MODE, MacMode.HASHED.value)),
        mac_hash_key=_mac_hash_key(hass, entry),
        min_rssi=int(entry.options.get(OPT_MIN_RSSI, DEFAULT_MIN_RSSI)),
    )
    before = hass.data.setdefault(_TOLD, {}).pop(entry.entry_id, None)
    if before is not None:
        conn.scan.told = before.told
    if owed := hass.data.setdefault(_OWED, {}).pop(entry.entry_id, None):
        conn.take_over(owed)
    entry.runtime_data = conn
    async_adopt(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))

    @callback
    def _discovered(_event: Event | None = None) -> None:
        async_close_old_discoveries(hass)

    entry.async_on_unload(hass.bus.async_listen(EVENT_FLOW_DISCOVERED, _discovered))
    _discovered()

    @callback
    def _forget(_now: datetime) -> None:
        # Also when nothing is heard or read any more (ADR-0028).
        conn.heard.expire()

    entry.async_on_unload(
        async_track_time_interval(
            hass, _forget, timedelta(seconds=EXPIRE_EVERY_SECONDS), cancel_on_shutdown=True
        )
    )

    async def _stopping(_event: Event) -> None:
        # Bluetooth on the host goes on without Home Assistant, and would keep the
        # Biscuit connected to nobody.
        await conn.async_close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stopping))
    if entry.options.get(OPT_KEEP_CONNECTED, True):
        conn.async_keep_connected(
            lambda work: entry.async_create_background_task(hass, work, f"{DOMAIN} link {address}")
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.unique_id == ONLY_BOARDS:
        return True
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        # It stays as it is until Home Assistant is restarted, and can still be stopped.
        return False
    conn: BiscuitConnection = entry.runtime_data
    # Drop any captured raw lines and cancel the capture timers before the
    # connection goes away.
    conn.capture.shutdown()
    await conn.async_close()
    hass.data[_TOLD][entry.entry_id] = conn.scan
    hass.data[_OWED][entry.entry_id] = conn.stops
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _audit_log(hass: HomeAssistant) -> AuditLog:
    """The one audit log of this Home Assistant, whichever Biscuit it is about."""
    if _AUDIT not in hass.data:
        hass.data[_AUDIT] = AuditLog(hass.config.path(AUDIT_LOG_FILENAME), _LOGGER)
    return hass.data[_AUDIT]


def _put_on_record(hass: HomeAssistant, record: dict[str, Any]) -> Future[bool]:
    """Put one record in the audit log, in another thread: nothing waits for the disk."""
    log = _audit_log(hass)
    written = log.put(record)
    hass.async_add_executor_job(log.drain)
    return written


async def _async_audit(hass: HomeAssistant, record: dict[str, Any]) -> bool:
    """The same for what must be on disk before it happens; False when that failed."""
    return await audit.on_record(_put_on_record(hass, record))


def _stops(hass: HomeAssistant) -> Counter[str]:
    return hass.data.setdefault(_STOPS, Counter())


def _entry_for_device(hass: HomeAssistant, device_id: str) -> ConfigEntry:
    if dr.async_get(hass).async_get(device_id) is None:
        raise ServiceValidationError("unknown device")
    if (entry := entry_for_device(hass, device_id)) is None:
        raise ServiceValidationError("device is not a Biscuit")
    return entry


def _connection_for(
    hass: HomeAssistant, entry: ConfigEntry, *, by_app: bool = False
) -> BiscuitConnection:
    """The connection for a command that has passed the checks and is sent next.

    Who wants something of the Biscuit is noted, also while Home Assistant has it
    not loaded: the app's scans do not go on with it afterwards (ADR-0035). Nothing
    may be awaited before the command is sent, or it can be another connection.
    """
    conn: BiscuitConnection | None = getattr(entry, "runtime_data", None)
    waiting = hass.data.setdefault(_TOLD, {})
    scan = conn.scan if conn else waiting.setdefault(entry.entry_id, ScanState())
    scan.asked(by_app=by_app)
    if conn is None:
        raise ServiceValidationError("this Biscuit is not loaded at the moment")
    return conn


async def _async_send(
    conn: BiscuitConnection,
    command: str,
    ble_command: str,
    shown: str | None = None,
    wanted: Callable[[], bool] = lambda: True,
) -> None:
    """Write one command, turning a failure into an error the UI can show.

    A Biscuit that cannot be reached, or a link that fails mid-write, used to
    surface as whatever the Bluetooth stack raised, which Home Assistant shows
    as an unknown error. The reason is kept in the message.
    """
    try:
        await conn.async_send(ble_command, shown=shown, wanted=wanted)
    except CalledOffError:
        raise
    except Exception as exc:
        raise HomeAssistantError(f"could not send {command} to the Biscuit: {exc}") from exc


async def async_run_command(
    hass: HomeAssistant,
    entry: ConfigEntry,
    key: str,
    *,
    caller: Caller,
    args: str = "",
    confirm: str = "",
    allow_gated: bool = True,
) -> None:
    """Run one catalogue command on the Biscuit of ``entry``.

    The single path for the ``run_command`` action and the device's buttons, so
    the interlocks and the audit log apply to both. ``allow_gated=False`` is
    for callers that must never be able to run an attack whatever the options
    say (the buttons): the master switch and the terms acceptance are then
    treated as off, and the shared core refuses and audits any gated key.
    ``caller`` goes into the audit log. What the app did not ask for ends the
    turns that its scans take (ADR-0035).

    Only an attack waits for the disk, for the terms and for its record. Whatever
    changes meanwhile (the options, or somebody presses Stop) ends it. Everything
    else goes out before anything else can happen, a stop above all.
    """
    payload = {"command": "run", "key": key, "args": args, "confirm": confirm}
    spec = catalogue_entry(payload)
    stops = _stops(hass)
    if spec is not None and spec.stops:
        stops[entry.entry_id] += 1
    checked, before = getattr(entry, "runtime_data", None), stops[entry.entry_id]
    address = entry.data[CONF_ADDRESS]
    attacks_enabled = False
    terms_accepted = False
    if allow_gated and spec is not None and spec.attack:
        attacks_enabled = bool(entry.options.get(OPT_ATTACKS_ENABLED, False))
        # First interlock: re-verify the first-run terms acceptance at invocation
        # time (defence in depth — not only at the configuration phase).
        ledger = AcceptanceLedger(hass.config.config_dir)
        terms_accepted = await hass.async_add_executor_job(
            ledger.is_accepted, address, _entry_region(hass, entry)
        )
    try:
        p = plan(payload, attacks_enabled=attacks_enabled, terms_accepted=terms_accepted)
    except CommandError as exc:
        if spec is not None and spec.audited:
            _put_on_record(
                hass,
                audit.of_command(audit.REFUSED, spec, caller, device=address, detail=str(exc)),
            )
        raise ServiceValidationError(f"command refused: {exc}") from exc

    spec = INDEX[p.command]
    attempt = audit.of_command(audit.ATTEMPT, spec, caller, device=address, frame=p.shown)

    def came_to(event: str, detail: str = "") -> None:
        if p.audit:
            _put_on_record(hass, audit.outcome(attempt, event, detail))

    def wanted() -> bool:
        return not p.is_attack or stops[entry.entry_id] == before

    try:
        if checked is not None and p.is_attack:
            if not await _async_audit(hass, attempt):
                came_to(audit.FAILED, audit.AUDIT_UNAVAILABLE)
                raise HomeAssistantError(f"command refused: {audit.AUDIT_UNAVAILABLE}")
        elif checked is not None and p.audit:
            _put_on_record(hass, attempt)
        try:
            conn = _connection_for(hass, entry, by_app=caller.source == audit.PROXIED)
        except HomeAssistantError:
            came_to(audit.FAILED, "not_loaded")
            raise
        if p.is_attack and conn is not checked:
            # Saving the options loads the entry anew, and may close an interlock.
            came_to(audit.FAILED, "loaded_anew")
            raise HomeAssistantError("this Biscuit was loaded anew meanwhile, so nothing was sent")
        try:
            await _async_send(conn, p.command, p.ble_command, p.shown, wanted)
        except HomeAssistantError:
            came_to(audit.FAILED, "send_failed")
            raise
    except CalledOffError:
        came_to(audit.FAILED, "stopped_meanwhile")
        raise HomeAssistantError("command refused: stopped_meanwhile") from None
    except asyncio.CancelledError:  # an automation that was started again, for one
        came_to(audit.FAILED, "cancelled")
        raise
    conn.set_scan_state("idle" if spec.stops else spec.key, p.scan_type)
    came_to(audit.SENT)


async def async_stop_scan(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Stop whatever scan the Biscuit of ``entry`` is running."""
    _stops(hass)[entry.entry_id] += 1
    conn = _connection_for(hass, entry)
    await _async_send(conn, "stop_scan", "CMD:stopscan:")
    conn.set_scan_state("idle")


async def async_release(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Leave the Biscuit of ``entry`` to somebody else for ten minutes (ADR-0038)."""
    _stops(hass)[entry.entry_id] += 1  # nor is an attack still wanted that waits for the link
    release = _connection_for(hass, entry).async_release()
    # Once begun it is finished, also when the automation that asked for it is not.
    await asyncio.shield(hass.async_create_task(release, f"{DOMAIN} release"))


def _by_action(call: ServiceCall) -> Caller:
    return Caller(audit.ACTION, call.context.user_id)


async def async_check_caller(
    hass: HomeAssistant, entry: ConfigEntry, key: str, caller: Caller, context: Context
) -> None:
    """Refuse a command that is not for everyone, unless an administrator asks (ADR-0036).

    An automation calls without a user. Only an administrator can write one, so
    what it does is what an administrator chose to offer. A script runs as the
    person who started it, and is that person's call.
    """
    spec = catalogue_entry({"command": "run", "key": key})
    if caller.user is None or spec is None or spec.for_everyone:
        return
    user = await hass.auth.async_get_user(caller.user)
    if user is not None and user.is_admin:
        return
    refused = audit.of_command(
        audit.REFUSED,
        spec,
        caller,
        device=entry.data[CONF_ADDRESS],
        detail="admin_required",
    )
    _put_on_record(hass, refused)
    if user is None:
        raise UnknownUser(context=context)
    raise Unauthorized(context=context)


def _async_register_services(hass: HomeAssistant) -> None:
    async def _run(call: ServiceCall) -> None:
        entry = _entry_for_device(hass, call.data["device_id"])
        caller = _by_action(call)
        await async_check_caller(hass, entry, call.data["key"], caller, call.context)
        await async_run_command(
            hass,
            entry,
            call.data["key"],
            args=call.data.get("args", ""),
            confirm=call.data.get("confirm", ""),
            caller=caller,
        )

    async def _stop(call: ServiceCall) -> None:
        await async_stop_scan(hass, _entry_for_device(hass, call.data["device_id"]))

    async def _scan_bt(call: ServiceCall) -> None:
        # Passive scan: allow_gated stays True (its default) but sniffbt is not a
        # gated command, so no interlock applies; the type is validated in core.
        await async_run_command(
            hass,
            _entry_for_device(hass, call.data["device_id"]),
            "sniffbt",
            args=f"type={call.data.get('type', 'all')}",
            caller=_by_action(call),
        )

    hass.services.async_register(DOMAIN, SERVICE_RUN, _run, schema=RUN_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP, _stop, schema=STOP_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SCAN_BT, _scan_bt, schema=SCAN_BT_SCHEMA)
