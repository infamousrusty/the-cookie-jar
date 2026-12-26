"""The Cookie Jar's Home Assistant half: Biscuits over HA Bluetooth, entities, actions.

Works with ESPHome Bluetooth Proxy nodes and/or a local adapter; the HA host does
NOT need its own Bluetooth adapter. Commands reuse the project's shared, tested
core (vendored under ./core/), including the attack gating and audit logging.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import voluptuous as vol
from homeassistant.config_entries import EVENT_FLOW_DISCOVERED, ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util.hass_dict import HassKey

from .const import (
    AUDIT_LOG_FILENAME,
    CONF_ADDRESS,
    CONF_MAC_HASH_KEY,
    DEFAULT_MIN_RSSI,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_MAC_MODE,
    OPT_MIN_RSSI,
    OPT_REGION,
)
from .coordinator import BiscuitConnection
from .core import legal
from .core.catalogue import BT_SCAN_TYPES, INDEX, STOP_COMMANDS
from .core.commands import CommandError, plan
from .core.heard import EXPIRE_EVERY_SECONDS
from .core.identity import MacMode, generate_key_hex, key_from_hex
from .core.scan_state import ScanState
from .entity import entry_for_device
from .legacy import async_adopt, async_close_old_discoveries
from .legal_store import AcceptanceLedger
from .websocket import async_register as _async_register_websocket

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR, Platform.BUTTON]

# ``ScanState.told`` by entry id, for while an entry is loaded anew, which saving
# its options does: a Stop from just before that must not be forgotten.
_TOLD: HassKey[dict[str, ScanState]] = HassKey(f"{DOMAIN}_told")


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


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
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
    entry.runtime_data = conn
    # First: connecting can take a minute, in which Home Assistant may be stopped.
    async_adopt(hass, entry)

    # Connect lazily; a proxy may not have the device connectable yet. Try once
    # but don't fail setup if it isn't reachable this instant.
    try:
        await conn.async_connect()
    except Exception as exc:
        _LOGGER.warning("initial connect to %s deferred: %s", address, exc)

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
    _async_register_services(hass)
    # The add-on's interface reaches this Biscuit through these (ADR-0016).
    _async_register_websocket(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        # It stays as it is until Home Assistant is restarted, and can still be stopped.
        return False
    conn: BiscuitConnection = entry.runtime_data
    # Drop any captured raw lines and cancel the capture timers before the
    # connection goes away.
    conn.capture.shutdown()
    await conn.async_close()
    hass.data[_TOLD][entry.entry_id] = conn.scan
    return True


async def _async_reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _append_audit_line(path: str, line: str) -> None:
    """Blocking file append; run in the executor, never on the event loop."""
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:
        _LOGGER.error("audit write failed: %s", exc)


async def _async_audit(
    hass: HomeAssistant,
    entry: ConfigEntry,
    *,
    command: str,
    ble: str,
    is_attack: bool,
    ok: bool,
    detail: str,
) -> None:
    """Append one audit record. Awaited, so the record is on disk before the
    command it describes is sent (or its refusal is reported)."""
    record = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "address": entry.data.get(CONF_ADDRESS),
        "command": command,
        "ble": ble,
        "attack": is_attack,
        "ok": ok,
        "detail": detail,
    }
    line = json.dumps(record)
    await hass.async_add_executor_job(
        _append_audit_line, hass.config.path(AUDIT_LOG_FILENAME), line
    )
    _LOGGER.warning("AUDIT %s", line)


def _entry_for_device(hass: HomeAssistant, device_id: str) -> ConfigEntry:
    if dr.async_get(hass).async_get(device_id) is None:
        raise HomeAssistantError("unknown device")
    if (entry := entry_for_device(hass, device_id)) is None:
        raise HomeAssistantError("device is not a Biscuit")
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
        raise HomeAssistantError("this Biscuit is not loaded at the moment")
    return conn


async def _async_send(conn: BiscuitConnection, command: str, ble_command: str) -> None:
    """Write one command, turning a failure into an error the UI can show.

    A Biscuit that cannot be reached, or a link that fails mid-write, used to
    surface as whatever the Bluetooth stack raised, which Home Assistant shows
    as an unknown error. The reason is kept in the message.
    """
    try:
        await conn.async_send(ble_command)
    except Exception as exc:
        raise HomeAssistantError(f"could not send {command} to the Biscuit: {exc}") from exc


async def async_run_command(
    hass: HomeAssistant,
    entry: ConfigEntry,
    key: str,
    *,
    args: str = "",
    confirm: str = "",
    allow_gated: bool = True,
    by_app: bool = False,
) -> None:
    """Run one catalogue command on the Biscuit of ``entry``.

    The single path for the ``run_command`` action and the device's buttons, so
    the interlocks and the audit log apply to both. ``allow_gated=False`` is
    for callers that must never be able to run an attack whatever the options
    say (the buttons): the master switch and the terms acceptance are then
    treated as off, and the shared core refuses and audits any gated key.
    ``by_app`` marks what the app asked for: anything else ends the turns that
    its scans take (ADR-0035).
    """
    checked: BiscuitConnection | None = getattr(entry, "runtime_data", None)
    address = entry.data[CONF_ADDRESS]
    attacks_enabled = False
    terms_accepted = False
    if allow_gated:
        attacks_enabled = bool(entry.options.get(OPT_ATTACKS_ENABLED, False))
        # First interlock: re-verify the first-run terms acceptance at invocation
        # time (defence in depth — not only at the configuration phase).
        ledger = AcceptanceLedger(hass.config.config_dir)
        terms_accepted = await hass.async_add_executor_job(
            ledger.is_accepted, address, _entry_region(hass, entry)
        )
    payload = {"command": "run", "key": key, "args": args, "confirm": confirm}
    try:
        p = plan(payload, attacks_enabled=attacks_enabled, terms_accepted=terms_accepted)
    except CommandError as exc:
        spec = INDEX.get(key.strip())  # as ``plan`` reads it
        if spec is not None and spec.audited:
            await _async_audit(
                hass,
                entry,
                command=spec.key,
                ble="(refused)",
                is_attack=spec.attack,
                ok=False,
                detail=str(exc),
            )
        raise HomeAssistantError(f"command refused: {exc}") from exc

    def loaded() -> bool:
        # Saving the options loads the entry anew, and may close an interlock.
        return checked is not None and getattr(entry, "runtime_data", None) is checked

    async def on_record(ble: str, ok: bool, detail: str) -> None:
        await _async_audit(
            hass,
            entry,
            command=p.command,
            ble=ble,
            is_attack=p.is_attack,
            ok=ok,
            detail=detail,
        )

    if p.audit:
        if loaded():
            await on_record(p.ble_command, True, "sent")
        if not loaded():
            anew = getattr(entry, "runtime_data", None) is not None
            await on_record("(not sent)", False, "loaded anew" if anew else "not loaded")
    conn = _connection_for(hass, entry, by_app=by_app)
    if p.audit and conn is not checked:
        raise HomeAssistantError("this Biscuit was loaded anew meanwhile, so nothing was sent")
    if p.is_attack:
        _LOGGER.warning("ATTACK command sent to %s: %s", address, p.ble_command)
    await _async_send(conn, p.command, p.ble_command)
    spec = INDEX.get(p.command)
    if spec is not None:
        stopped = spec.command in STOP_COMMANDS
        conn.set_scan_state("idle" if stopped else spec.key, p.scan_type)


async def async_stop_scan(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Stop whatever scan the Biscuit of ``entry`` is running."""
    conn = _connection_for(hass, entry)
    await _async_send(conn, "stop_scan", "CMD:stopscan:")
    conn.set_scan_state("idle")


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_RUN):
        return

    async def _run(call: ServiceCall) -> None:
        await async_run_command(
            hass,
            _entry_for_device(hass, call.data["device_id"]),
            call.data["key"],
            args=call.data.get("args", ""),
            confirm=call.data.get("confirm", ""),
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
        )

    hass.services.async_register(DOMAIN, SERVICE_RUN, _run, schema=RUN_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP, _stop, schema=STOP_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_SCAN_BT, _scan_bt, schema=SCAN_BT_SCHEMA)
