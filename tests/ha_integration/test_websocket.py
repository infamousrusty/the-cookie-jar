"""The app's WebSocket commands (ADR-0016), inside a real Home Assistant core.

Four subjects. The device list says what the app needs, nothing the Biscuit
observed, and whether the attack master switch is on. The command path runs
the full catalogue through the integration's own gated ``async_run_command``,
so a benign command is sent and an offensive one is let through only with all
three interlocks (terms accepted, master switch, confirm echo) and is audited.
Every refusal carries the shared core's own token, never exception text. And
only an administrator may use either command.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakes import ADDRESS, Scanner
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.biscuit_recon.const import (
    AUDIT_LOG_FILENAME,
    CONF_ADDRESS,
    CONF_FIRMWARE,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from custom_components.biscuit_recon.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

PROXY_MAC = "AA:BB:CC:00:11:22"
ATTACK = "atk_rickroll"  # a gated command that needs no arguments
REGION = "uk_eu"


async def add_entry(hass, *, options=None, data=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Cookie C5",
        data={CONF_ADDRESS: ADDRESS, CONF_FIRMWARE: "v1.7.52", **(data or {})},
        options=options or {},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


async def accept_terms(hass) -> None:
    ledger = AcceptanceLedger(hass.config.config_dir)
    await hass.async_add_executor_job(
        lambda: ledger.record(device_id=ADDRESS, region=REGION, accepted_by="test")
    )


@pytest.fixture
async def entry(hass, link):
    link.connectable_scanners = [Scanner(PROXY_MAC, f"cs-1 ({PROXY_MAC})")]
    entry = await add_entry(hass)
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def device_id(hass, entry) -> str:
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def call(client, **message):
    await client.send_json_auto_id(message)
    return await client.receive_json()


def audit_lines(hass) -> list[dict]:
    path = Path(hass.config.path(AUDIT_LOG_FILENAME))
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


# -- the device list ------------------------------------------------------------


async def test_the_list_describes_each_loaded_biscuit(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(client, type="biscuit_recon/devices")
    assert reply["success"], reply
    [device] = reply["result"]["devices"]
    assert device == {
        "device_id": device_id(hass, entry),
        "name": "Cookie C5",
        "address": ADDRESS,
        "firmware": "v1.7.52",
        "connected": True,
        "available": device["available"],
        "connection_path": "proxy",
        "proxy": "cs-1",
        "reachability": device["reachability"],
        "seconds_since_seen": device["seconds_since_seen"],
        "scan_state": "idle",
        "counts": {"bt": 0, "ap": 0, "sta": 0},
        "attacks_enabled": False,
    }


async def test_the_list_reports_the_attack_master_switch(hass, hass_ws_client, link):
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True})
    client = await hass_ws_client(hass)
    reply = await call(client, type="biscuit_recon/devices")
    assert reply["result"]["devices"][0]["attacks_enabled"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_list_holds_no_observation_and_no_proxy_address(
    hass, hass_ws_client, link, entry
):
    conn = entry.runtime_data
    conn.last_bt = {"mac": "11:22:33:44:55:66", "name": "Someone's phone"}
    conn.last_ap = {"bssid": "66:55:44:33:22:11", "ssid": "HomeNet"}
    conn.counts["bt"] = 3
    client = await hass_ws_client(hass)
    reply = await call(client, type="biscuit_recon/devices")
    text = str(reply["result"])
    for leaked in ("11:22:33:44:55:66", "Someone", "66:55:44:33:22:11", "HomeNet", PROXY_MAC):
        assert leaked not in text
    assert reply["result"]["devices"][0]["counts"]["bt"] == 3


async def test_an_unloaded_biscuit_is_not_listed(hass, hass_ws_client, link, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    reply = await call(client, type="biscuit_recon/devices")
    assert reply["result"] == {"devices": []}


# -- the command path: benign commands ------------------------------------------


@pytest.mark.parametrize(
    ("key", "written", "state"),
    [
        ("stopscan", b"CMD:stopscan:", "idle"),
        ("scan_ap", b"CMD:scanap:", "scan_ap"),
        ("sniffbt_all", b"CMD:sniffbt:type=all", "sniffbt_all"),
    ],
)
async def test_a_benign_command_is_sent(hass, hass_ws_client, link, entry, key, written, state):
    client = await hass_ws_client(hass)
    reply = await call(
        client, type="biscuit_recon/command", device_id=device_id(hass, entry), key=key
    )
    assert reply["success"], reply
    assert reply["result"] == {"sent": key}
    assert link.client.writes == [written]
    assert entry.runtime_data.scan_state == state
    # A benign command is not audited.
    assert audit_lines(hass) == []


# -- the command path: the three interlocks -------------------------------------


async def test_an_attack_runs_only_with_every_interlock_and_is_audited(hass, hass_ws_client, link):
    """Master switch on, terms accepted, confirm echoes the key: it is sent."""
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION})
    await accept_terms(hass)
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="biscuit_recon/command",
        device_id=device_id(hass, entry),
        key=ATTACK,
        confirm=ATTACK,
    )
    assert reply["success"], reply
    assert reply["result"] == {"sent": ATTACK}
    assert link.client.writes == [b"CMD:attack:type=rickroll"]
    [record] = audit_lines(hass)
    assert (record["command"], record["ok"], record["attack"]) == (ATTACK, True, True)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("options", "accept", "confirm", "token"),
    [
        # Master switch on and terms accepted, but no confirm echo.
        ({OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION}, True, "", "attack_requires_confirm"),
        # Confirm given and terms accepted, but the master switch is off.
        ({OPT_REGION: REGION}, True, ATTACK, "attacks_disabled"),
        # Master switch on and confirm given, but the terms were never accepted.
        ({OPT_ATTACKS_ENABLED: True, OPT_REGION: REGION}, False, ATTACK, "terms_not_accepted"),
    ],
)
async def test_an_attack_is_refused_and_audited_when_an_interlock_is_open(
    hass, hass_ws_client, link, options, accept, confirm, token
):
    entry = await add_entry(hass, options=options)
    if accept:
        await accept_terms(hass)
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="biscuit_recon/command",
        device_id=device_id(hass, entry),
        key=ATTACK,
        confirm=confirm,
    )
    assert reply["error"] == {"code": "command_refused", "message": token}
    assert link.client.writes == []
    # The refused attempt is on the audit record.
    [record] = audit_lines(hass)
    assert (record["command"], record["ok"], record["attack"]) == (ATTACK, False, True)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_an_unknown_key_is_refused(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="biscuit_recon/command",
        device_id=device_id(hass, entry),
        key="not_a_real_key",
    )
    assert reply["error"] == {"code": "command_refused", "message": "unknown_key"}
    assert link.client.writes == []
    # An unknown key names no catalogue entry, so there is nothing to audit.
    assert audit_lines(hass) == []


async def test_a_command_needing_arguments_is_refused_without_them(
    hass, hass_ws_client, link, entry
):
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="biscuit_recon/command",
        device_id=device_id(hass, entry),
        key="portal_delete",  # requires args
    )
    assert reply["error"] == {"code": "command_refused", "message": "args_required"}
    assert link.client.writes == []


# -- the command path: failures -------------------------------------------------


async def test_an_unknown_device_is_not_found(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(client, type="biscuit_recon/command", device_id="nope", key="stopscan")
    assert reply["error"] == {"code": "not_found", "message": "unknown_device"}


async def test_an_unreachable_biscuit_is_reported_without_the_exception_text(
    hass, hass_ws_client, link, entry
):
    link.write_error = OSError("secret internal detail")
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="biscuit_recon/command",
        device_id=device_id(hass, entry),
        key="scan_ap",
    )
    assert reply["error"] == {"code": "unreachable", "message": "send_failed"}
    assert "secret internal detail" not in str(reply)
    assert entry.runtime_data.scan_state == "idle"


# -- who may use them -----------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        {"type": "biscuit_recon/devices"},
        {"type": "biscuit_recon/command", "device_id": "x", "key": "stopscan"},
    ],
)
async def test_a_user_who_is_not_an_administrator_is_refused(
    hass, hass_ws_client, hass_admin_user, link, entry, message
):
    hass_admin_user.groups = []
    client = await hass_ws_client(hass)
    reply = await call(client, **message)
    assert reply["error"]["code"] == "unauthorized"
    assert link.client.writes == []
