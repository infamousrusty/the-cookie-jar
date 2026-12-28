"""The config entry as Home Assistant runs it: set-up, entities, services,
diagnostics. These cover what only a real core can show: that the default
configuration works end to end, and what reaches the state machine."""

from __future__ import annotations

import json
import logging
import threading
from datetime import timedelta
from pathlib import Path

import pytest
import voluptuous as vol
from fakes import ADDRESS, Scanner
from harness import (
    MockConfigEntry,
    async_fire_time_changed,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import EVENT_STATE_CHANGED
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service import async_get_all_descriptions
from homeassistant.util import dt as dt_util
from on_record import async_written, on_record

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar.const import (
    AUDIT_LOG_FILENAME,
    AVAILABLE_AFTER_LOSS_SECONDS,
    CONF_ADDRESS,
    CONF_MAC_HASH_KEY,
    DOMAIN,
    OPT_MAC_MODE,
    UPDATE_COOLDOWN_SECONDS,
)
from custom_components.the_cookie_jar.core import audit
from custom_components.the_cookie_jar.core.catalogue import BT_SCAN_TYPES
from custom_components.the_cookie_jar.diagnostics import async_get_config_entry_diagnostics

BT_LINE = b"DATA:BT:Tag,11:22:33:44:55:66,-60,BLE\n"
AP_LINE = b"DATA:AP:Example,02:00:00:00:00:02,6,-50,WPA2\n"

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


def new_entry(hass, *, data=None, options=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Biscuit",
        data={CONF_ADDRESS: ADDRESS, **(data or {})},
        options=options or {},
    )
    entry.add_to_hass(hass)
    return entry


async def set_up(hass, entry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


@pytest.fixture
async def entry(hass, link):
    """A loaded entry with the default options; unloaded again afterwards."""
    entry = new_entry(hass)
    await set_up(hass, entry)
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def state_of(hass, platform: str, suffix: str):
    """State of one of the entry's entities, found by unique id.

    Entity ids are derived from names and differ between Home Assistant
    releases; unique ids are the integration's own and do not.
    """
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ADDRESS}_{suffix}")
    assert entity_id is not None, suffix
    return hass.states.get(entity_id)


async def cooldown(hass) -> None:
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=UPDATE_COOLDOWN_SECONDS + 0.1)
    )
    await hass.async_block_till_done()


# -- the per-entry key ---------------------------------------------------------


async def test_set_up_creates_a_secret_key_once_and_keeps_it(hass, link, entry):
    key = entry.data[CONF_MAC_HASH_KEY]
    assert len(bytes.fromhex(key)) == 32
    assert entry.runtime_data._policy.mac_hash_key == bytes.fromhex(key)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.data[CONF_MAC_HASH_KEY] == key  # pseudonyms stay stable
    assert entry.data[CONF_ADDRESS] == ADDRESS  # the rest of the data is intact


async def test_two_entries_get_different_keys(hass, link):
    first = new_entry(hass)
    second = MockConfigEntry(domain=DOMAIN, title="Other", data={CONF_ADDRESS: "AA:BB:CC:00:00:02"})
    second.add_to_hass(hass)
    await set_up(hass, first)  # setting up the domain loads every entry of it
    assert second.state is ConfigEntryState.LOADED
    assert first.data[CONF_MAC_HASH_KEY] != second.data[CONF_MAC_HASH_KEY]
    for item in (first, second):
        assert await hass.config_entries.async_unload(item.entry_id)


@pytest.mark.parametrize("stored", ["", "not hex", "abcd", 12345])
async def test_an_unusable_stored_key_is_replaced_and_reported(hass, link, stored, caplog):
    entry = new_entry(hass, data={CONF_MAC_HASH_KEY: stored})
    with caplog.at_level(logging.WARNING, logger=integration.__name__):
        await set_up(hass, entry)
    assert len(bytes.fromhex(entry.data[CONF_MAC_HASH_KEY])) == 32
    assert any("unusable" in r.message for r in caplog.records)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_key_is_created_in_every_mode_so_switching_to_hashed_works(hass, link):
    entry = new_entry(hass, options={OPT_MAC_MODE: "raw"})
    await set_up(hass, entry)
    assert CONF_MAC_HASH_KEY in entry.data
    assert await hass.config_entries.async_unload(entry.entry_id)


# -- default configuration, end to end -----------------------------------------


async def test_default_mode_shows_a_pseudonym_for_a_bluetooth_observation(hass, link):
    """Regression: with no key the default (hashed) mode raised on every
    Bluetooth observation, so none was ever counted or shown."""
    er.async_get(hass).async_get_or_create("sensor", DOMAIN, f"{ADDRESS}_bt")  # switched on
    entry = new_entry(hass)
    await set_up(hass, entry)
    before = dt_util.utcnow() - timedelta(seconds=1)
    link.client.send(BT_LINE)
    await hass.async_block_till_done()

    state = state_of(hass, "sensor", "bt")
    assert before <= dt_util.parse_datetime(state.state) <= dt_util.utcnow()
    assert len(state.attributes["id"]) == 24
    assert "11:22:33" not in json.dumps(state.as_dict(), default=str)
    assert state_of(hass, "sensor", "scan").attributes["bt"] == 1
    assert entry.runtime_data.line_errors == 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_last_sensor_has_the_time_of_its_own_kind_and_moves_on(hass, link, freezer):
    for kind in ("bt", "ap"):  # switched on
        er.async_get(hass).async_get_or_create("sensor", DOMAIN, f"{ADDRESS}_{kind}")
    entry = new_entry(hass)
    await set_up(hass, entry)
    begin, times = dt_util.utcnow().replace(microsecond=0) + timedelta(minutes=1), []
    for minute, line in enumerate((AP_LINE, BT_LINE, AP_LINE)):
        freezer.move_to(begin + timedelta(minutes=minute))
        link.client.send(line)
        await cooldown(hass)
        shown = [dt_util.parse_datetime(state_of(hass, "sensor", k).state) for k in ("ap", "bt")]
        times.append([when and round((when - begin).total_seconds() / 60) for when in shown])
    assert times == [[0, None], [0, 1], [2, 1]]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_entities_of_a_biscuit_and_their_ids(hass, entry):
    """Written out by hand: dashboards, automations and the history go by these ids."""
    ours = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert {e.unique_id.removeprefix(f"{ADDRESS}_"): e.entity_id for e in ours} == {
        "link": "sensor.biscuit_link",
        "scan": "sensor.biscuit_scan_state",
        "bt": "sensor.biscuit_last_bt_observation",
        "ap": "sensor.biscuit_last_wi_fi_ap",
        "last_seen": "sensor.biscuit_last_seen",
        "conn_path": "sensor.biscuit_connection_path",
        "connectivity": "binary_sensor.biscuit_connectivity",
        "btn_scan_bt": "button.biscuit_start_bluetooth_scan",
        "btn_scan_wifi": "button.biscuit_start_wi_fi_scan",
        "btn_stop_scan": "button.biscuit_stop_scan",
        "btn_release": "button.biscuit_release_for_10_minutes",
    }
    assert hass.states.get("sensor.biscuit_scan_state").name == "Biscuit Scan state"


async def test_a_scan_writes_entity_state_at_a_bounded_rate(hass, link, entry):
    changes = []
    hass.bus.async_listen(EVENT_STATE_CHANGED, lambda event: changes.append(event))

    for _ in range(300):
        link.client.send(BT_LINE)
    await hass.async_block_till_done()
    first_burst = len(changes)
    await cooldown(hass)

    entities = len(hass.states.async_entity_ids())
    assert first_burst <= entities  # one write per entity, not one per notification
    assert len(changes) <= 2 * entities
    assert state_of(hass, "sensor", "scan").attributes["bt"] == 300


async def test_a_dropped_link_is_shown_by_the_entities(hass, link, entry):
    assert state_of(hass, "sensor", "link").state == "connected"
    assert state_of(hass, "binary_sensor", "connectivity").state == "on"
    link.reachable = False
    link.drop()
    await hass.async_block_till_done()
    assert state_of(hass, "sensor", "link").state == "disconnected"
    # The two that say whether it is there wait: it is usually back in a moment.
    assert state_of(hass, "binary_sensor", "connectivity").state == "on"
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=AVAILABLE_AFTER_LOSS_SECONDS + 1)
    )
    await hass.async_block_till_done()
    assert state_of(hass, "binary_sensor", "connectivity").state == "off"
    assert state_of(hass, "sensor", "scan").state == "unavailable"


async def test_unload_closes_the_link(hass, link, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert link.client.closed is True


async def test_set_up_succeeds_when_the_biscuit_is_not_reachable_yet(hass, link):
    link.reachable = False
    entry = new_entry(hass)
    await set_up(hass, entry)
    assert state_of(hass, "sensor", "link").state == "disconnected"
    assert await hass.config_entries.async_unload(entry.entry_id)


# -- services ------------------------------------------------------------------


def device_id(hass, entry) -> str:
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device.id


async def test_stop_scan_is_written_to_the_biscuit(hass, link, entry):
    await hass.services.async_call(
        DOMAIN, "stop_scan", {"device_id": device_id(hass, entry)}, blocking=True
    )
    assert link.client.writes == [b"CMD:stopscan:"]


async def test_a_scan_command_is_written_and_sets_the_scan_state(hass, link, entry):
    await hass.services.async_call(
        DOMAIN,
        "run_command",
        {"device_id": device_id(hass, entry), "key": "scan_ap"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert link.client.writes == [b"CMD:scanap:"]
    assert state_of(hass, "sensor", "scan").state == "scan_ap"


async def test_run_command_passes_validated_args(hass, link, entry):
    await hass.services.async_call(
        DOMAIN,
        "run_command",
        {"device_id": device_id(hass, entry), "key": "sniffbt", "args": "type=airtag"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert link.client.writes == [b"CMD:sniffbt:type=airtag"]


async def test_run_command_refuses_a_bad_arg_value(hass, link, entry):
    with pytest.raises(HomeAssistantError, match="command refused"):
        await hass.services.async_call(
            DOMAIN,
            "run_command",
            {"device_id": device_id(hass, entry), "key": "sniffbt", "args": "type=spoof"},
            blocking=True,
        )
    assert link.client.writes == []


async def test_start_bt_scan_service_writes_the_chosen_type(hass, link, entry):
    await hass.services.async_call(
        DOMAIN,
        "start_bt_scan",
        {"device_id": device_id(hass, entry), "type": "flipper"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert link.client.writes == [b"CMD:sniffbt:type=flipper"]
    assert state_of(hass, "sensor", "scan").state == "sniffbt"


async def test_the_form_offers_every_bluetooth_scan_and_each_is_sent(hass, link, entry):
    form = (await async_get_all_descriptions(hass))[DOMAIN]["start_bt_scan"]
    offered = form["fields"]["type"]["selector"]["select"]["options"]
    assert sorted(offered) == sorted(BT_SCAN_TYPES)
    for kind in offered:
        await hass.services.async_call(
            DOMAIN,
            "start_bt_scan",
            {"device_id": device_id(hass, entry), "type": kind},
            blocking=True,
        )
    assert link.client.writes == [f"CMD:sniffbt:type={kind}".encode() for kind in offered]
    # Passive, all of them: no interlock and no audit record.
    assert on_record(hass) == []


async def test_start_bt_scan_defaults_to_all(hass, link, entry):
    await hass.services.async_call(
        DOMAIN, "start_bt_scan", {"device_id": device_id(hass, entry)}, blocking=True
    )
    await hass.async_block_till_done()
    assert link.client.writes == [b"CMD:sniffbt:type=all"]


async def test_start_bt_scan_rejects_undocumented_type(hass, link, entry):
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "start_bt_scan",
            {"device_id": device_id(hass, entry), "type": "spoof"},
            blocking=True,
        )
    assert link.client.writes == []


async def test_a_refused_attack_is_audited_off_the_event_loop(hass, link, entry, monkeypatch):
    loop_thread = threading.get_ident()
    writer_threads = []
    real = audit._append

    def recording(path, line, **how):
        writer_threads.append(threading.get_ident())
        real(path, line, **how)

    monkeypatch.setattr(audit, "_append", recording)

    with pytest.raises(HomeAssistantError, match="refused"):
        await hass.services.async_call(
            DOMAIN,
            "run_command",
            {"device_id": device_id(hass, entry), "key": "atk_deauth_basic", "args": "ap=1"},
            blocking=True,
        )

    await async_written(hass)
    assert writer_threads and loop_thread not in writer_threads
    [record] = on_record(hass)
    assert (record["event"], record["command"]) == ("refused", "atk_deauth_basic")
    assert link.client.writes == []  # nothing was sent


async def test_an_audit_write_failure_is_reported_not_raised(hass, link, entry, caplog):
    blocked = Path(hass.config.path(AUDIT_LOG_FILENAME))
    blocked.mkdir()  # a directory where the log file should be
    with (
        caplog.at_level(logging.ERROR, logger=integration.__name__),
        pytest.raises(HomeAssistantError, match="refused"),
    ):
        await hass.services.async_call(
            DOMAIN,
            "run_command",
            {"device_id": device_id(hass, entry), "key": "atk_deauth_basic", "args": "ap=1"},
            blocking=True,
        )
    with caplog.at_level(logging.ERROR, logger=integration.__name__):
        await async_written(hass)
    assert any("audit write failed" in r.message for r in caplog.records)


# -- diagnostics ---------------------------------------------------------------


async def test_diagnostics_never_contain_the_key_or_an_address(hass, link, entry):
    link.client.send(BT_LINE)
    dump = json.dumps(await async_get_config_entry_diagnostics(hass, entry), default=str)
    assert entry.data[CONF_MAC_HASH_KEY] not in dump
    assert ADDRESS not in dump
    assert "11:22:33" not in dump
    assert '"dropped_lines": 0' in dump


@pytest.mark.parametrize(
    ("scanner_name", "kept"),
    [
        ("proxy-1 (AA:BB:CC:00:00:09)", "proxy-1 (**REDACTED**)"),
        ("proxy-1 (aa-bb-cc-00-00-09)", "proxy-1 (**REDACTED**)"),
        ("hci0 (00:00:00:00:00:01)", "hci0 (**REDACTED**)"),
        ("proxy-1", "proxy-1"),
    ],
)
async def test_diagnostics_keep_the_scanner_name_without_its_address(
    hass, link, scanner_name, kept
):
    """Home Assistant names a scanner "<name> (<its address>)". The first
    download from real hardware carried the proxy's address that way."""
    link.connectable_scanners = [Scanner("AA:BB:CC:00:00:09", scanner_name)]
    entry = new_entry(hass)
    await set_up(hass, entry)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["health"]["connection_source"] == kept
    assert "00:00:09" not in json.dumps(diagnostics, default=str).replace("-", ":").upper()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnostics_in_raw_mode_hold_no_observed_name_or_address(hass, link):
    """Raw MAC mode shows addresses in the entities; the download still must not."""
    entry = new_entry(hass, options={OPT_MAC_MODE: "raw"})
    await set_up(hass, entry)
    link.client.send(b"DATA:BT:Sams iPhone,11:22:33:44:55:66,-60,BLE\n")
    link.client.send(b"DATA:AP:HomeNetwork,10:20:30:40:50:60,6,-50,WPA2\n")
    conn = entry.runtime_data
    assert conn.last_bt["id"] == "11:22:33:44:55:66"  # raw mode is in effect
    assert conn.last_ap["ssid"] == "HomeNetwork"
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    dump = json.dumps(diagnostics, default=str)
    for secret in ("Sams iPhone", "HomeNetwork", "11:22:33", "10:20:30", ADDRESS):
        assert secret not in dump, secret
    # What diagnosis needs is still there.
    assert diagnostics["last_bt"]["rssi"] == -60
    assert diagnostics["last_ap"]["channel"] == 6
    assert diagnostics["health"]["counts"] == {"bt": 1, "ap": 1}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_what_only_the_live_list_shows_stays_there(hass, link, caplog):
    """Where a client has been, and what was found: not in a state, which Home
    Assistant stores, nor in a download or a log."""
    entry = new_entry(hass, options={OPT_MAC_MODE: "raw"})
    await set_up(hass, entry)
    with caplog.at_level(logging.DEBUG, logger="custom_components.the_cookie_jar"):
        link.client.send(
            b"DATA:PROBE:02:00:00:00:00:01,Asked-for,6,-60\n"
            b"DATA:DEAUTH:02:00:00:00:00:02,02:00:00:00:00:03,02:00:00:00:00:04,6,-60,deauth\n"
            b"DATA:META:02:00:00:00:00:05,Found,-60,0x01AB,company\n"
        )
        await hass.async_block_till_done()
        await cooldown(hass)
    listed = json.dumps(entry.runtime_data.heard.snapshot(10))
    states = json.dumps([state.as_dict() for state in hass.states.async_all()], default=str)
    dump = json.dumps(await async_get_config_entry_diagnostics(hass, entry), default=str)
    for secret in ("Asked-for", "Found", "02:00:00:00:00:02"):
        assert secret in listed
    for secret in ("Asked-for", "Found", "02:00:00"):
        assert secret not in states
        assert secret not in dump
        assert secret not in caplog.text
    assert await hass.config_entries.async_unload(entry.entry_id)
