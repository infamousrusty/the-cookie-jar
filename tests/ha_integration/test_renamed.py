"""A Biscuit that was set up under the integration's old name (ADR-0034).

The config flow takes it over from there in one step, or it is claimed again
after a person deleted it there. These tests pin what neither must cost: entity
ids, which history, dashboards and automations hang on, and what a person
changed about the entities; and that a Biscuit is never set up in both. The old
integration is stood in for by one that registers real entities the way its last
release did.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fakes import ADDRESS
from harness import (
    OLDEST,
    MockConfigEntry,
    MockModule,
    MockPlatform,
    async_fire_time_changed,
    mock_config_flow,
    mock_integration,
    mock_platform,
)
from homeassistant.components import websocket_api
from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import (
    SOURCE_BLUETOOTH,
    SOURCE_IGNORE,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlow,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.util.dt import utcnow
from test_config_flow import discovery, offers, start_claim, submit_claim

import custom_components.the_cookie_jar as integration
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.mqtt_publisher import MqttPublisher
from biscuit_bridge.runner import Runner
from biscuit_bridge.scans import TOPIC_IDS
from biscuit_bridge.webui_app.server import build_shell_app
from custom_components.the_cookie_jar.const import (
    CONF_ADDRESS,
    CONF_MAC_HASH_KEY,
    DIS_FIRMWARE_CHAR,
    DOMAIN,
    LEGACY_DOMAIN,
    OPT_ATTACKS_ENABLED,
    OPT_MIN_RSSI,
)

OTHER = "AA:BB:CC:00:00:02"

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


class OldSensor(SensorEntity):
    """An entity as the old integration registered it."""

    _attr_native_value = "old"
    _attr_should_poll = False

    def __init__(self, address: str, suffix: str) -> None:
        self._attr_unique_id = f"{address}_{suffix}"
        self._attr_name = f"Kitchen {suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(LEGACY_DOMAIN, address)},
            connections={("bluetooth", address)},
            name="Kitchen",
            manufacturer="BiscuitProject",
            model="Biscuit (BLE)",
        )


class OldFlow(ConfigFlow):
    """The old integration's config flow, which discovers Biscuits as well."""

    VERSION = 1

    async def async_step_bluetooth(self, discovery_info):
        await self.async_set_unique_id(discovery_info.address)
        return await self.async_step_claim()

    async def async_step_claim(self, user_input=None):
        return self.async_show_form(step_id="claim")


@pytest.fixture
def old_integration(hass):
    """The integration under its old name, installed."""

    async def setup_entry(hass, entry):
        await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
        return True

    async def unload_entry(hass, entry):
        return await hass.config_entries.async_unload_platforms(entry, ["sensor"])

    async def add_sensors(hass, entry, async_add_entities):
        async_add_entities(OldSensor(entry.data[CONF_ADDRESS], name) for name in ("scan", "ap"))

    mock_integration(
        hass,
        MockModule(LEGACY_DOMAIN, async_setup_entry=setup_entry, async_unload_entry=unload_entry),
        built_in=False,
    )
    mock_platform(hass, f"{LEGACY_DOMAIN}.sensor", MockPlatform(async_setup_entry=add_sensors))
    mock_platform(hass, f"{LEGACY_DOMAIN}.config_flow", None)
    with mock_config_flow(LEGACY_DOMAIN, OldFlow):
        yield


@pytest.fixture(autouse=True)
async def _unload_new_entries(hass):
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def old_entry(hass, address=ADDRESS, **kwargs) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=LEGACY_DOMAIN, unique_id=address, data={CONF_ADDRESS: address}, **kwargs
    )
    entry.add_to_hass(hass)
    return entry


async def load(hass, entry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def delete(hass, entry) -> None:
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()


async def claim(hass, link):
    """Add the Biscuit to The Cookie Jar as a person does."""
    link.readable = {DIS_FIRMWARE_CHAR: b"v1.7.52"}
    result = await submit_claim(hass, await start_claim(hass))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    return result["result"]


async def claim_beside(hass):
    """An entry of The Cookie Jar for a Biscuit that is in the old integration as well."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, data={CONF_ADDRESS: ADDRESS})
    entry.add_to_hass(hass)
    await load(hass, entry)
    return entry


def entity_id(hass, domain, suffix, address=ADDRESS):
    return er.async_get(hass).async_get_entity_id("sensor", domain, f"{address}_{suffix}")


async def test_a_claim_under_the_new_name_keeps_the_entities(hass, link, old_integration):
    before = old_entry(hass)
    await load(hass, before)
    registry = er.async_get(hass)
    area = ar.async_get(hass).async_create("Kitchen")
    renamed = registry.async_update_entity(
        entity_id(hass, LEGACY_DOMAIN, "scan"),
        new_entity_id="sensor.what_the_biscuit_does",
        name="What it does",
        area_id=area.id,
    )
    off = entity_id(hass, LEGACY_DOMAIN, "ap")
    registry.async_update_entity(off, disabled_by=er.RegistryEntryDisabler.USER)

    await delete(hass, before)
    after = await claim(hass, link)

    kept = registry.async_get("sensor.what_the_biscuit_does")
    assert (kept.platform, kept.unique_id) == (DOMAIN, f"{ADDRESS}_scan")
    assert kept.config_entry_id == after.entry_id
    assert kept.id == renamed.id  # what an automation made in the editor refers to
    assert (kept.name, kept.area_id) == ("What it does", area.id)
    assert hass.states.get(kept.entity_id).state == "unknown"  # ours, not "old"
    assert registry.async_get(off).platform == DOMAIN
    assert registry.async_get(off).disabled_by is er.RegistryEntryDisabler.USER
    # Every entity is on the new device, and none is left under the old name.
    ours = er.async_entries_for_config_entry(registry, after.entry_id)
    assert len({entity.device_id for entity in ours}) == 1
    assert {entity.platform for entity in registry.entities.values()} == {DOMAIN}
    assert not [key for key in registry.deleted_entities if key[1] == LEGACY_DOMAIN]


async def test_an_entity_id_that_was_taken_since_is_not_taken_back(hass, link, old_integration):
    before = old_entry(hass)
    await load(hass, before)
    wanted = entity_id(hass, LEGACY_DOMAIN, "scan")
    await delete(hass, before)
    er.async_get(hass).async_get_or_create(
        "sensor", "template", "other", suggested_object_id=wanted.partition(".")[2]
    )
    await claim(hass, link)
    assert er.async_get(hass).async_get(wanted).platform == "template"
    assert entity_id(hass, DOMAIN, "scan") not in (None, wanted)


async def test_only_this_biscuits_entities_are_adopted(hass, link, old_integration):
    first, second = old_entry(hass), old_entry(hass, OTHER)
    await load(hass, first)
    entities, devices = er.async_get(hass), dr.async_get(hass)
    # Another integration's: one like ours, and one that no Biscuit ever had.
    for name in ("scan", "mood"):
        foreign = entities.async_get_or_create("sensor", "elsewhere", f"{ADDRESS}_{name}")
        entities.async_remove(foreign.entity_id)
    theirs = MockConfigEntry(domain="elsewhere")
    theirs.add_to_hass(hass)
    device = devices.async_get_or_create(
        config_entry_id=theirs.entry_id, identifiers={("elsewhere", ADDRESS)}
    )
    devices.async_update_device(device.id, name_by_user="Somebody else's")
    await delete(hass, first)
    await delete(hass, second)
    ours = await claim(hass, link)
    left = {(key[1], key[2]) for key in entities.deleted_entities}
    assert left == {
        ("elsewhere", f"{ADDRESS}_scan"),
        ("elsewhere", f"{ADDRESS}_mood"),
        (LEGACY_DOMAIN, f"{OTHER}_scan"),
        (LEGACY_DOMAIN, f"{OTHER}_ap"),
    }
    assert entity_id(hass, DOMAIN, "scan") and not entity_id(hass, DOMAIN, "mood")
    (device,) = dr.async_entries_for_config_entry(devices, ours.entry_id)
    assert device.name_by_user is None


async def open_take_over(hass, source=SOURCE_USER):
    """Add the Biscuit to The Cookie Jar while the old integration has it."""
    found = source == SOURCE_BLUETOOTH
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": source}, data=discovery() if found else None
    )
    if not found:
        # Connected to the old integration, it is not heard: it is offered from there.
        ((marker, field),) = result["data_schema"].schema.items()
        assert [option["value"] for option in field.config["options"]] == [ADDRESS, "boards"]
        assert marker.default() == ADDRESS
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_ADDRESS: ADDRESS.lower()}
        )
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "take_over")
    return result["flow_id"]


@pytest.mark.parametrize("source", [SOURCE_USER, SOURCE_BLUETOOTH])
async def test_a_biscuit_in_the_old_integration_is_taken_over_as_it_is(
    hass, link, old_integration, caplog, source
):
    data = {CONF_ADDRESS: ADDRESS, CONF_MAC_HASH_KEY: "ab" * 32, "firmware": "v1.7.52"}
    options = {OPT_ATTACKS_ENABLED: True, OPT_MIN_RSSI: -70}
    before = MockConfigEntry(
        domain=LEGACY_DOMAIN, unique_id=ADDRESS, title="Cookie", data=data, options=options
    )
    before.add_to_hass(hass)
    await load(hass, before)
    entities, devices = er.async_get(hass), dr.async_get(hass)
    area = ar.async_get(hass).async_create("Kitchen")
    label = lr.async_get(hass).async_create("Radio").label_id
    (old_device,) = dr.async_entries_for_config_entry(devices, before.entry_id)
    devices.async_update_device(
        old_device.id, name_by_user="On the shelf", area_id=area.id, labels={label}
    )
    scan = entity_id(hass, LEGACY_DOMAIN, "scan")

    flow_id = await open_take_over(hass, source)
    # Nothing has changed yet, and closing the form leaves it that way.
    assert before.state is ConfigEntryState.LOADED
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    after = result["result"]
    assert (after.title, dict(after.data), dict(after.options)) == ("Cookie", data, options)
    assert after.unique_id == ADDRESS and after.state is ConfigEntryState.LOADED
    assert not hass.config_entries.async_entries(LEGACY_DOMAIN)
    assert entities.async_get(scan).platform == DOMAIN
    device = devices.async_get(entities.async_get(scan).device_id)
    assert device.identifiers == {(DOMAIN, ADDRESS)}
    assert (device.name_by_user, device.area_id, device.labels) == (
        "On the shelf",
        area.id,
        {label},
    )
    # What it reports itself is there as well, not only what was kept.
    assert device.sw_version == "v1.7.52"
    # What was kept is used once: a later start leaves alone what was set since.
    devices.async_update_device(device.id, name_by_user="In the shed")
    assert await hass.config_entries.async_reload(after.entry_id)
    assert devices.async_get(device.id).name_by_user == "In the shed"
    assert "did not let go" not in caplog.text


def old_commands(hass, entry) -> list[str]:
    """Let the old integration answer the app; returns the commands that it is given."""
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    given: list[str] = []

    @websocket_api.websocket_command({"type": f"{LEGACY_DOMAIN}/devices"})
    def devices(hass, connection, msg):
        told = given[-1] if given else "idle"
        there = {
            "device_id": device.id,
            "name": "Kitchen",
            "address": ADDRESS,
            "connected": True,
            "available": True,
            "scan_state": told,
            "scan_told": told,
            "topics": sorted(TOPIC_IDS),
        }
        loaded = hass.config_entries.async_entries(LEGACY_DOMAIN)
        connection.send_result(msg["id"], {"devices": [there] if loaded else []})

    @websocket_api.websocket_command(
        {
            "type": f"{LEGACY_DOMAIN}/command",
            "device_id": device.id,
            "key": str,
            "args": str,
            "confirm": str,
        }
    )
    def command(hass, connection, msg):
        given.append(msg["key"])
        connection.send_result(msg["id"], {"sent": msg["key"]})

    websocket_api.async_register_command(hass, devices)
    websocket_api.async_register_command(hass, command)
    return given


async def test_scans_that_take_turns_do_not_wait_for_the_old_device(
    hass, link, old_integration, app_client, aiohttp_client, tmp_path
):
    """The app's own routes: it is the same Biscuit, and is listed once and can be stopped."""
    before = old_entry(hass)
    await load(hass, before)
    given = old_commands(hass, before)
    config = BridgeConfig()
    config.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    config.attacks.audit_log = str(tmp_path / "audit.jsonl")
    runner = Runner(config, MqttPublisher(config))
    page = await aiohttp_client(build_shell_app(runner, ha_devices=app_client))

    async def listed() -> tuple[str, list]:
        remote = (await (await page.get("/api/control/devices")).json())["homeassistant"]
        [device] = remote["devices"]
        return f"/api/control/devices/ha/{device['device_id']}", remote["taking_turns"]

    async def post(path: str, body: dict) -> int:
        return (await page.post(path, json=body, headers={"X-Cookie-Jar-Request": "1"})).status

    old, waiting = await listed()
    chosen = ["networks", "airtag"]
    assert waiting == []
    assert await post(f"{old}/scan", {"listen": chosen, "seconds": 60}) == 201
    assert given == ["scan_ap"]

    await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()

    new, waiting = await listed()
    assert new != old
    assert waiting == []
    heard = await (await page.get(f"{new}/heard")).json()
    assert (heard["rota"]["chosen"], heard["rota"]["ended"]) == (chosen, "restarted")
    assert await post(f"{new}/command", {"key": "stopscan"}) == 200
    assert link.client.writes == [b"CMD:stopscan:"]
    assert given == ["scan_ap"]


async def test_a_disabled_biscuit_is_taken_over_and_enabled(hass, link, old_integration):
    before = old_entry(hass)
    await load(hass, before)
    scan = entity_id(hass, LEGACY_DOMAIN, "scan")
    await hass.config_entries.async_set_disabled_by(before.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(scan).disabled_by

    result = await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not hass.config_entries.async_entries(LEGACY_DOMAIN)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), result["result"].entry_id)
    assert device.disabled_by is None
    assert er.async_get(hass).async_get(scan).disabled_by is None
    assert hass.states.get(scan).state == "unknown"


async def test_a_device_that_was_switched_off_stays_off(hass, link, old_integration):
    before = old_entry(hass)
    await load(hass, before)
    devices = dr.async_get(hass)
    (old_device,) = dr.async_entries_for_config_entry(devices, before.entry_id)
    devices.async_update_device(old_device.id, disabled_by=dr.DeviceEntryDisabler.USER)
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    (device,) = dr.async_entries_for_config_entry(devices, result["result"].entry_id)
    assert device.disabled_by is dr.DeviceEntryDisabler.USER
    # Switched on again, everything on it works, but for a sensor that the old one here
    # did not have and that a new install has switched off.
    devices.async_update_device(device.id, disabled_by=None)
    await hass.async_block_till_done()
    ours = er.async_entries_for_config_entry(er.async_get(hass), result["result"].entry_id)
    assert len(ours) == 11
    assert [e.unique_id for e in ours if e.disabled_by] == [f"{ADDRESS}_bt"]


async def test_a_last_sensor_stays_switched_on_and_keeps_its_id(hass, link, old_integration):
    """Up to 1.0.0-alpha.9 every install had them on, with an id that Home Assistant made."""
    er.async_get(hass).async_get_or_create(
        "sensor", LEGACY_DOMAIN, f"{ADDRESS}_ap", suggested_object_id="last_wi_fi_ap"
    )
    await load(hass, old_entry(hass))
    await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    assert entity_id(hass, DOMAIN, "ap") == "sensor.last_wi_fi_ap"
    assert hass.states.get("sensor.last_wi_fi_ap").attributes["device_class"] == "timestamp"


async def discover(hass, domain, address=ADDRESS):
    """Home Assistant hears the Biscuit and offers to add it."""
    result = await hass.config_entries.flow.async_init(
        domain, context={"source": SOURCE_BLUETOOTH}, data=discovery(address)
    )
    assert result["type"] is FlowResultType.FORM


async def test_a_biscuit_that_is_also_discovered_can_be_taken_over(hass, link, old_integration):
    """As after a restart, before the old integration has its connection back."""
    await load(hass, old_entry(hass))
    await discover(hass, DOMAIN)
    result = await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not offers(hass)


async def test_the_old_integrations_discoveries_are_closed(hass, link, old_integration):
    """Its files are still there, so Home Assistant offers each Biscuit twice."""
    await load(hass, old_entry(hass))
    await discover(hass, LEGACY_DOMAIN)
    await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    assert not offers(hass)
    # And so is every later one; ours stays.
    await discover(hass, LEGACY_DOMAIN)
    await discover(hass, DOMAIN, OTHER)
    await discover(hass, LEGACY_DOMAIN, OTHER)
    # Home Assistant announces discoveries at most once a second.
    async_fire_time_changed(hass, utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert offers(hass) == [(DOMAIN, OTHER)]


async def test_a_biscuit_in_both_is_removed_from_the_old_one(hass, link, old_integration):
    """Added to the old one again; the app then asks to take it over."""
    ours = await claim(hass, link)
    before = old_entry(hass, title="Kitchen")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "leftover")
    assert hass.config_entries.async_get_entry(before.entry_id)  # not before it is confirmed
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "leftover_removed")
    assert not hass.config_entries.async_entries(LEGACY_DOMAIN)
    assert ours.state is ConfigEntryState.LOADED


async def test_one_that_has_left_the_old_one_meanwhile_is_only_already_set_up(
    hass, link, old_integration
):
    await claim(hass, link)
    before = old_entry(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["step_id"] == "leftover"
    await hass.config_entries.async_remove(before.entry_id)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")


async def test_one_ignored_here_is_taken_over_all_the_same(hass, link, old_integration):
    await load(hass, old_entry(hass))
    MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, source=SOURCE_IGNORE).add_to_hass(hass)
    result = await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is ConfigEntryState.LOADED


async def test_an_old_integration_that_does_not_let_go_is_named(
    hass, link, old_integration, caplog
):
    before = old_entry(hass, title="Cookie")
    await load(hass, before)
    flow_id = await open_take_over(hass)
    before.mock_state(hass, ConfigEntryState.FAILED_UNLOAD)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "did not let go of Cookie: restart Home Assistant" in caplog.text


def watch_connecting(monkeypatch, link, look) -> None:
    """Have ``look`` called whenever a connection to the Biscuit is about to be made."""

    async def establish(*args, **kwargs):
        look()
        return await link.establish(*args, **kwargs)

    monkeypatch.setattr("bleak_retry_connector.establish_connection", establish)


async def test_the_old_one_lets_go_before_the_new_one_connects(
    hass, link, old_integration, monkeypatch
):
    """A Biscuit accepts one connection."""
    before = old_entry(hass)
    await load(hass, before)
    held = []
    watch_connecting(monkeypatch, link, lambda: held.append(before.state))
    await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    assert held == [ConfigEntryState.NOT_LOADED]


async def cut_off(hass, before, *, entities_written: bool = False) -> MockConfigEntry:
    """What is on the disk when the power goes seconds after a Biscuit was taken over.

    Home Assistant writes its config entries a second after a change and its
    registries after ten (three minutes while it starts), so the new entry can be
    there with the old one gone, and every entity and device still as it was. Each
    registry has its own ten seconds, which start again when something else changes
    in it: the entities can have been written and the devices not.
    """
    if before.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(before.entry_id)
    for state in hass.states.async_all("sensor"):
        hass.states.async_remove(state.entity_id)
    after = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDRESS, title=before.title, data=before.data, options={}
    )
    after.add_to_hass(hass)
    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, before.entry_id):
        if entities_written:
            entities.async_update_entity_platform(
                entity.entity_id, DOMAIN, new_config_entry_id=after.entry_id, new_device_id=None
            )
    del hass.config_entries._entries[before.entry_id]
    return after


@pytest.mark.parametrize("entities_written", [False, True])
async def test_a_take_over_that_was_cut_off_is_finished_at_the_next_start(
    hass, link, old_integration, entities_written
):
    before = old_entry(hass)
    await load(hass, before)
    entities, devices = er.async_get(hass), dr.async_get(hass)
    area = ar.async_get(hass).async_create("Kitchen")
    (old_device,) = dr.async_entries_for_config_entry(devices, before.entry_id)
    devices.async_update_device(old_device.id, name_by_user="On the shelf", area_id=area.id)
    scan = entity_id(hass, LEGACY_DOMAIN, "scan")
    entities.async_update_entity(scan, new_entity_id="sensor.what_it_does", name="What it does")
    off = entity_id(hass, LEGACY_DOMAIN, "ap")
    entities.async_update_entity(off, disabled_by=er.RegistryEntryDisabler.USER)

    after = await cut_off(hass, before, entities_written=entities_written)
    await load(hass, after)

    kept = entities.async_get("sensor.what_it_does")
    assert (kept.platform, kept.config_entry_id, kept.name) == (
        DOMAIN,
        after.entry_id,
        "What it does",
    )
    assert hass.states.get(kept.entity_id).state == "unknown"
    assert entities.async_get(off).platform == DOMAIN
    assert entities.async_get(off).disabled_by is er.RegistryEntryDisabler.USER
    device = devices.async_get(kept.device_id)
    assert device.identifiers == {(DOMAIN, ADDRESS)}
    assert (device.name_by_user, device.area_id) == ("On the shelf", area.id)
    # Home Assistant then clears the device of the old entry, and nothing with it.
    dr.async_cleanup(hass, devices, entities)
    await hass.async_block_till_done()
    assert devices.async_get(old_device.id) is None
    assert entities.async_get("sensor.what_it_does") and entities.async_get(off)
    assert {entity.platform for entity in entities.entities.values()} == {DOMAIN}


async def test_a_biscuit_claimed_right_after_a_start_gets_what_a_power_cut_left(
    hass, link, old_integration
):
    """Deleted in Biscuit Recon, and the power went before its entities were gone.

    Home Assistant has called them unavailable by then, and clears them ten seconds
    after its start.
    """
    before = old_entry(hass)
    await load(hass, before)
    registry, scan = er.async_get(hass), entity_id(hass, LEGACY_DOMAIN, "scan")
    after = await cut_off(hass, before)
    registry.async_get(scan).write_unavailable_state(hass)
    assert hass.states.get(scan).state == "unavailable"
    await load(hass, after)
    assert registry.async_get(scan).platform == DOMAIN
    assert hass.states.get(scan).state == "unknown"


async def test_one_that_was_disabled_and_cut_off_is_enabled(hass, link, old_integration):
    before = old_entry(hass)
    await load(hass, before)
    scan = entity_id(hass, LEGACY_DOMAIN, "scan")
    await hass.config_entries.async_set_disabled_by(before.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    await load(hass, await cut_off(hass, before))
    assert er.async_get(hass).async_get(scan).disabled_by is None
    assert hass.states.get(scan).state == "unknown"


@pytest.mark.parametrize("entities_written", [False, True])
async def test_a_device_that_was_switched_off_stays_off_after_a_power_cut(
    hass, link, old_integration, entities_written
):
    before = old_entry(hass)
    await load(hass, before)
    devices = dr.async_get(hass)
    (old_device,) = dr.async_entries_for_config_entry(devices, before.entry_id)
    devices.async_update_device(old_device.id, disabled_by=dr.DeviceEntryDisabler.USER)
    await hass.async_block_till_done()
    after = await cut_off(hass, before, entities_written=entities_written)
    await load(hass, after)
    (device,) = dr.async_entries_for_config_entry(devices, after.entry_id)
    assert device.disabled_by is dr.DeviceEntryDisabler.USER


@pytest.mark.parametrize("cut", [False, True])
async def test_an_area_or_a_label_that_is_gone_does_not_stand_in_the_way(
    hass, link, old_integration, cut
):
    """Home Assistant keeps such a device, and refuses the same for a new one."""
    before = old_entry(hass)
    await load(hass, before)
    devices, areas, labels = dr.async_get(hass), ar.async_get(hass), lr.async_get(hass)
    area = areas.async_create("Attic").id
    gone, there = (labels.async_create(name).label_id for name in ("Gone", "There"))
    (old_device,) = dr.async_entries_for_config_entry(devices, before.entry_id)
    devices.async_update_device(
        old_device.id, name_by_user="On the shelf", area_id=area, labels={gone, there}
    )
    # Without the event that takes them off the devices, as in an older installation.
    del areas.areas[area], labels.labels[gone]
    if cut:
        after = await cut_off(hass, before)
        await load(hass, after)
    else:
        result = await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
        await hass.async_block_till_done()
        after = result["result"]
    assert after.state is ConfigEntryState.LOADED
    (device,) = dr.async_entries_for_config_entry(devices, after.entry_id)
    assert (device.name_by_user, device.area_id, device.labels) == ("On the shelf", None, {there})


async def test_what_a_power_cut_left_is_adopted_and_nothing_else(hass, link, old_integration):
    other, before = old_entry(hass, OTHER), old_entry(hass)
    await load(hass, before)
    entities, devices = er.async_get(hass), dr.async_get(hass)
    (others_device,) = dr.async_entries_for_config_entry(devices, other.entry_id)
    devices.async_update_device(others_device.id, name_by_user="In the shed")
    after = await cut_off(hass, before)
    # Another Biscuit's, cut off as well: its own entry finds it.
    others = entity_id(hass, LEGACY_DOMAIN, "scan", OTHER)
    del hass.config_entries._entries[other.entry_id]
    # One without an entry, from the configuration file, with a unique id like ours.
    foreign = entities.async_get_or_create("sensor", "template", f"{ADDRESS}_scan").entity_id
    # One that is there under the new name already.
    twice = entity_id(hass, LEGACY_DOMAIN, "ap")
    ours = entities.async_get_or_create("sensor", DOMAIN, f"{ADDRESS}_ap", config_entry=after)
    await load(hass, after)
    left = {entity.entity_id: entity.platform for entity in entities.entities.values()}
    assert (left[others], left[foreign], left[twice], left[ours.entity_id]) == (
        LEGACY_DOMAIN,
        "template",
        LEGACY_DOMAIN,
        DOMAIN,
    )
    (device,) = dr.async_entries_for_config_entry(devices, after.entry_id)
    assert device.name_by_user is None


async def test_the_device_is_only_looked_for_once(hass, link, old_integration):
    """A later start does not put back what was set at the take-over."""
    before = old_entry(hass)
    await load(hass, before)
    devices = dr.async_get(hass)
    (old_device,) = dr.async_entries_for_config_entry(devices, before.entry_id)
    devices.async_update_device(old_device.id, name_by_user="Before")
    after = await cut_off(hass, before)
    await load(hass, after)
    (device,) = dr.async_entries_for_config_entry(devices, after.entry_id)
    devices.async_update_device(device.id, name_by_user="Since")
    assert await hass.config_entries.async_reload(after.entry_id)
    assert devices.async_get(device.id).name_by_user == "Since"


async def test_nothing_is_adopted_from_an_entry_that_is_still_there(hass, link, old_integration):
    """The same Biscuit in both, as when it was added to the old one again."""
    before = old_entry(hass)
    await load(hass, before)
    devices = dr.async_get(hass)
    (old_device,) = dr.async_entries_for_config_entry(devices, before.entry_id)
    devices.async_update_device(old_device.id, name_by_user="On the shelf")
    ours = await claim_beside(hass)
    for name in ("scan", "ap"):
        assert entity_id(hass, LEGACY_DOMAIN, name)
        assert entity_id(hass, DOMAIN, name)
    (device,) = dr.async_entries_for_config_entry(devices, ours.entry_id)
    if OLDEST:
        # One device for both there: they report the same Bluetooth address.
        assert device.id == old_device.id
    else:
        assert device.name_by_user is None
    # When the old one goes nothing is left to adopt: ours has it all by now.
    await delete(hass, before)
    assert await hass.config_entries.async_reload(ours.entry_id)
    entities = er.async_entries_for_config_entry(er.async_get(hass), ours.entry_id)
    unique_ids = [entity.unique_id for entity in entities]
    assert len(unique_ids) == len(set(unique_ids)) > 2


async def test_the_device_is_taken_over_before_the_connection_is_tried(
    hass, link, old_integration, monkeypatch
):
    """Connecting can take a minute, in which Home Assistant may be restarted."""
    before = old_entry(hass)
    await load(hass, before)
    (old_device,) = dr.async_entries_for_config_entry(dr.async_get(hass), before.entry_id)
    dr.async_get(hass).async_update_device(old_device.id, name_by_user="On the shelf")
    seen = []

    def look():
        registry = dr.async_get(hass)
        # The devices, or in earlier releases their ids.
        seen.extend(
            registry.async_get(getattr(item, "id", item)).name_by_user for item in registry.devices
        )

    watch_connecting(monkeypatch, link, look)
    await hass.config_entries.flow.async_configure(await open_take_over(hass), {})
    await hass.async_block_till_done()
    assert seen == ["On the shelf"]


async def test_a_biscuit_deleted_while_the_form_was_open_is_claimed(hass, link, old_integration):
    before = old_entry(hass)
    await load(hass, before)
    flow_id = await open_take_over(hass)
    await delete(hass, before)
    result = await hass.config_entries.flow.async_configure(flow_id, {})
    assert (result["type"], result["step_id"]) == (FlowResultType.FORM, "claim")


async def test_another_or_an_ignored_biscuit_in_the_old_integration_does_not_block(hass, link):
    old_entry(hass, OTHER)
    old_entry(hass, source=SOURCE_IGNORE)
    assert await start_claim(hass)


def test_both_string_files_are_the_same():
    """Home Assistant shows ``translations/en.json``; hassfest reads the other."""
    root = Path(integration.__file__).parent
    assert json.loads((root / "strings.json").read_text(encoding="utf-8")) == json.loads(
        (root / "translations" / "en.json").read_text(encoding="utf-8")
    )
