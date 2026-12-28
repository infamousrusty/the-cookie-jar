"""The scan buttons on a Biscuit's device page, inside a real Home Assistant core.

Two subjects. The buttons do what they say, including on a Biscuit whose link
has dropped or that cannot be reached. And they are not a second way to run
the catalogue: only passive commands are offered, and the path a button uses
refuses a gated command whatever the options and the acceptance ledger say.
"""

from __future__ import annotations

import dataclasses
import logging

import pytest
from fakes import ADDRESS
from harness import MockConfigEntry
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN, EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from on_record import on_record

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar import button
from custom_components.the_cookie_jar.const import (
    CONF_ADDRESS,
    DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_REGION,
)
from custom_components.the_cookie_jar.core.audit import BUTTON, Caller
from custom_components.the_cookie_jar.core.catalogue import (
    INDEX,
    CommandClass,
    CommandSpec,
    ParamKind,
    ParamSpec,
)
from custom_components.the_cookie_jar.legal_store import AcceptanceLedger

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

BY_BUTTON = Caller(BUTTON)
ATTACK = "atk_rickroll"  # a gated command that needs no arguments


async def add_entry(hass, *, options=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, title="Biscuit", data={CONF_ADDRESS: ADDRESS}, options=options or {}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


@pytest.fixture
async def entry(hass, link):
    entry = await add_entry(hass)
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def entity_id_of(hass, platform: str, suffix: str) -> str:
    """Entity ids differ between Home Assistant releases; unique ids do not."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{ADDRESS}_{suffix}")
    assert entity_id is not None, suffix
    return entity_id


async def press(hass, key: str) -> None:
    await hass.services.async_call(
        "button", "press", {"entity_id": entity_id_of(hass, "button", f"btn_{key}")}, blocking=True
    )
    await hass.async_block_till_done()


def scan_state(hass) -> str:
    return hass.states.get(entity_id_of(hass, "sensor", "scan")).state


# -- what the buttons do -------------------------------------------------------


async def test_the_scan_buttons_are_primary_controls_and_the_release_is_not(hass, link, entry):
    registry = er.async_get(hass)
    for key in ("scan_bt", "scan_wifi", "stop_scan"):
        entity_id = entity_id_of(hass, "button", f"btn_{key}")
        assert registry.async_get(entity_id).entity_category is None
        assert hass.states.get(entity_id).state == STATE_UNKNOWN  # never pressed
    release = registry.async_get(entity_id_of(hass, "button", "btn_release"))
    assert release.entity_category is EntityCategory.CONFIG
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    on_device = er.async_entries_for_device(registry, device.id)
    assert sum(e.domain == "button" for e in on_device) == 4


@pytest.mark.parametrize(
    ("key", "written", "state"),
    [
        ("scan_bt", b"CMD:sniffbt:type=all", "sniffbt_all"),
        ("scan_wifi", b"CMD:scanall:", "scan_all"),
    ],
)
async def test_a_scan_button_starts_its_scan(hass, link, entry, key, written, state):
    await press(hass, key)
    assert link.client.writes == [written]
    assert scan_state(hass) == state


async def test_the_stop_button_stops_the_scan(hass, link, entry):
    assert scan_state(hass) == "unknown"  # nobody has told it anything yet
    await press(hass, "scan_bt")
    await press(hass, "stop_scan")
    assert link.client.writes[-1] == b"CMD:stopscan:"
    assert scan_state(hass) == "idle"


async def test_a_button_stays_available_and_reconnects_after_the_link_drops(hass, link, entry):
    link.drop()
    await hass.async_block_till_done()
    button_id = entity_id_of(hass, "button", "btn_scan_bt")
    assert hass.states.get(button_id).state != STATE_UNAVAILABLE
    await press(hass, "scan_bt")
    assert len(link.clients) == 2  # a new connection was opened for the press
    assert link.client.writes == [b"CMD:sniffbt:type=all"]


async def test_a_press_on_an_unreachable_biscuit_fails_with_the_reason(hass, link, entry):
    link.drop()
    link.reachable = False
    with pytest.raises(HomeAssistantError, match=r"could not send sniffbt_all.*not reachable"):
        await press(hass, "scan_bt")
    with pytest.raises(HomeAssistantError, match=r"could not send stop_scan.*not reachable"):
        await press(hass, "stop_scan")
    assert scan_state(hass) != "sniffbt_all"  # a scan that never started is not shown


async def test_a_write_that_fails_is_reported_and_does_not_change_the_scan_state(hass, link, entry):
    link.write_error = OSError("link lost mid-write")
    with pytest.raises(HomeAssistantError, match=r"could not send scan_all.*link lost mid-write"):
        await press(hass, "scan_wifi")
    assert scan_state(hass) == "unknown"


async def test_the_actions_report_an_unreachable_biscuit_the_same_way(hass, link, entry):
    """Before, the action surfaced whatever the Bluetooth stack raised."""
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    link.drop()
    link.reachable = False
    with pytest.raises(HomeAssistantError, match=r"could not send scan_ap.*not reachable"):
        await hass.services.async_call(
            DOMAIN, "run_command", {"device_id": device.id, "key": "scan_ap"}, blocking=True
        )
    with pytest.raises(HomeAssistantError, match=r"could not send stop_scan.*not reachable"):
        await hass.services.async_call(DOMAIN, "stop_scan", {"device_id": device.id}, blocking=True)


# -- what the buttons cannot do ------------------------------------------------


def test_every_button_command_is_in_the_catalogue_and_passive():
    assert [b.key for b in button.offered_buttons()] == ["scan_bt", "scan_wifi", "stop_scan"]
    for description in button.BUTTONS:
        if description.command_key is not None:
            assert button.is_passive(INDEX[description.command_key]), description.key


@pytest.mark.parametrize(
    "stronger",
    [
        {"kind": CommandClass.ATTACK},
        {"kind": CommandClass.MANAGING},
        {"kind": CommandClass.ACTIVE},
        {"capture": True},
        {"active": True},
    ],
    ids=str,
)
def test_a_command_with_any_stronger_property_is_not_passive(stronger):
    plain = CommandSpec("k", "cmd", "Category", "Summary", CommandClass.PASSIVE)
    assert button.is_passive(plain) is True
    assert button.is_passive(dataclasses.replace(plain, **stronger)) is False


def test_a_command_that_needs_arguments_is_not_passive():
    # requires_args is derived from having a required operator parameter.
    plain = CommandSpec("k", "cmd", "Category", "Summary", CommandClass.PASSIVE)
    assert button.is_passive(plain) is True
    needs_args = dataclasses.replace(
        plain, params=(ParamSpec("x", ParamKind.ENUM, required=True, allowed=frozenset({"a"})),)
    )
    assert needs_args.requires_args is True
    assert button.is_passive(needs_args) is False


@pytest.mark.parametrize("change", ["gated", "removed"])
def test_a_button_whose_command_stops_being_passive_is_not_offered(monkeypatch, caplog, change):
    """The catalogue is vendored from the bridge and can change under the buttons."""
    index = dict(INDEX)
    if change == "gated":
        index["scan_all"] = dataclasses.replace(index["scan_all"], kind=CommandClass.ATTACK)
    else:
        del index["scan_all"]
    monkeypatch.setattr(button, "INDEX", index)
    with caplog.at_level(logging.ERROR, logger=button.__name__):
        offered = [b.key for b in button.offered_buttons()]
    assert offered == ["scan_bt", "stop_scan"]
    assert "scan_wifi is not offered" in caplog.text


async def test_a_press_always_takes_the_path_with_gated_commands_switched_off(
    hass, link, entry, monkeypatch
):
    calls = []

    async def recording(hass_, entry_, key, **kwargs):
        calls.append((entry_.entry_id, key, kwargs))

    monkeypatch.setattr(button, "async_run_command", recording)
    await press(hass, "scan_bt")
    await press(hass, "scan_wifi")
    assert calls == [
        (entry.entry_id, "sniffbt_all", {"allow_gated": False, "caller": BY_BUTTON}),
        (entry.entry_id, "scan_all", {"allow_gated": False, "caller": BY_BUTTON}),
    ]


async def test_the_button_path_refuses_an_attack_even_when_every_interlock_is_open(hass, link):
    """Master switch on, terms accepted, confirmation given: the action would
    send this command. The path the buttons use must still refuse it."""
    entry = await add_entry(hass, options={OPT_ATTACKS_ENABLED: True, OPT_REGION: "uk_eu"})
    ledger = AcceptanceLedger(hass.config.config_dir)
    await hass.async_add_executor_job(
        lambda: ledger.record(device_id=ADDRESS, region="uk_eu", accepted_by="test")
    )

    with pytest.raises(HomeAssistantError, match="refused"):
        await integration.async_run_command(
            hass, entry, ATTACK, confirm=ATTACK, allow_gated=False, caller=BY_BUTTON
        )
    assert link.client.writes == []
    [record] = on_record(hass)
    assert (record["event"], record["command"], record["source"]) == ("refused", ATTACK, "button")

    # The same call through the gated path is sent: the set-up above really
    # did open every interlock, so the refusal is the button path's own.
    await integration.async_run_command(hass, entry, ATTACK, confirm=ATTACK, caller=BY_BUTTON)
    assert link.client.writes == [b"CMD:attack:type=rickroll"]

    assert await hass.config_entries.async_unload(entry.entry_id)
