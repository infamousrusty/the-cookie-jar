"""The app's WebSocket commands (ADR-0016), inside a real Home Assistant core.

Three subjects. The device list says what the app needs and nothing the
Biscuit observed. The command path runs the three passive device commands and
nothing else, whatever the attack options and the acceptance ledger say. And
only an administrator may use either.
"""

from __future__ import annotations

import pytest
from fakes import ADDRESS, Scanner
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.biscuit_recon.const import (
    CONF_ADDRESS,
    CONF_FIRMWARE,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from custom_components.biscuit_recon.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

PROXY_MAC = "AA:BB:CC:00:11:22"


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
    }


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


# -- the command path -----------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "written", "state"),
    [
        ({"command": "start_bt_scan"}, b"CMD:sniffbt:type=all", "bt"),
        ({"command": "start_bt_scan", "scan_type": "all"}, b"CMD:sniffbt:type=all", "bt"),
        ({"command": "start_wifi_scan"}, b"CMD:scanap:", "wifi"),
        ({"command": "start_wifi_scan", "mode": "all"}, b"CMD:scanall:", "wifi"),
        ({"command": "stop_scan"}, b"CMD:stopscan:", "idle"),
    ],
)
async def test_each_passive_command_is_sent(
    hass, hass_ws_client, link, entry, fields, written, state
):
    client = await hass_ws_client(hass)
    reply = await call(
        client, type="biscuit_recon/command", device_id=device_id(hass, entry), **fields
    )
    assert reply["success"], reply
    assert reply["result"] == {"sent": fields["command"]}
    assert link.client.writes == [written]
    assert entry.runtime_data.scan_state == state


@pytest.mark.parametrize(
    "fields",
    [
        {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"},
        {"command": "run", "key": "scan_ap"},
        {"command": "connect", "address": ADDRESS},
        {"command": "set_min_rssi", "value": -50},
    ],
)
async def test_anything_but_a_device_command_is_refused_with_every_interlock_open(
    hass, hass_ws_client, link, fields
):
    """The options and the ledger say an attack may run; this path still refuses."""
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True, OPT_REGION: "GB"})
    AcceptanceLedger(hass.config.config_dir).record(
        device_id=ADDRESS, region="GB", accepted_by="test"
    )
    client = await hass_ws_client(hass)
    reply = await call(
        client, type="biscuit_recon/command", device_id=device_id(hass, entry), **fields
    )
    assert not reply["success"]
    assert reply["error"]["code"] == "invalid_format"
    assert link.client.writes == []
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_type_the_core_does_not_document_is_refused(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(
        client,
        type="biscuit_recon/command",
        device_id=device_id(hass, entry),
        command="start_bt_scan",
        scan_type="deauth",
    )
    assert reply["error"] == {"code": "command_refused", "message": "bad_type"}
    reply = await call(
        client,
        type="biscuit_recon/command",
        device_id=device_id(hass, entry),
        command="start_wifi_scan",
        mode="sta;CMD:x",
    )
    assert reply["error"] == {"code": "command_refused", "message": "bad_mode"}
    assert link.client.writes == []


async def test_an_unknown_device_is_not_found(hass, hass_ws_client, link, entry):
    client = await hass_ws_client(hass)
    reply = await call(client, type="biscuit_recon/command", device_id="nope", command="stop_scan")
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
        command="start_wifi_scan",
    )
    assert reply["error"] == {"code": "unreachable", "message": "send_failed"}
    assert entry.runtime_data.scan_state == "idle"


# -- who may use them -----------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        {"type": "biscuit_recon/devices"},
        {"type": "biscuit_recon/command", "device_id": "x", "command": "stop_scan"},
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
