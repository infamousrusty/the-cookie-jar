"""The examples in ``homeassistant/`` work, and name entities that exist.

The configuration, its fleet package and the dashboard are read as Home Assistant
reads them, into a core that has what they are about: two nodes that report over
MQTT and one Biscuit of the integration. A name that is changed on one side only
fails here.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from copy import deepcopy
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
from fakes import ADDRESS
from harness import MockConfigEntry, async_fire_mqtt_message
from homeassistant.components.logbook import CONFIG_SCHEMA as LOGBOOK_SCHEMA
from homeassistant.components.recorder import CONFIG_SCHEMA as RECORDER_SCHEMA
from homeassistant.components.recorder.services import SERVICE_PURGE_ENTITIES_SCHEMA
from homeassistant.config import merge_packages_config
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entityfilter import convert_include_exclude_filter
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component
from homeassistant.util.yaml import load_yaml_dict

from biscuit_bridge.commands import plan
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.mqtt_publisher import MqttPublisher, read_command
from custom_components.the_cookie_jar.const import CONF_ADDRESS, DOMAIN

EXAMPLES = Path(__file__).resolve().parents[2] / "homeassistant"
EXAMPLE = load_yaml_dict(str(EXAMPLES / "configuration.yaml"))
DASHBOARD = load_yaml_dict(str(EXAMPLES / "dashboards/recon.yaml"))
(PACKAGE,) = EXAMPLE["homeassistant"]["packages"].values()
NODES = ("node-01", "node-02")
PURGE = "Biscuit - nightly observation purge"

# What the package sets up besides MQTT entities, which come with the broker.
HELPERS = ("input_select", "input_number", "script", "automation")
# An entity id or a pattern of them, wherever it stands: also in a template.
ENTITY = re.compile(rf"\b(?:sensor|binary_sensor|button|event|{'|'.join(HELPERS)})\.[a-z0-9_*]+")

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


@pytest.fixture
def hass_config() -> dict:
    """Home Assistant's own configuration file: the MQTT integration reads the package's part."""
    return {"mqtt": deepcopy(PACKAGE["mqtt"])}


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The MQTT integration's own housekeeping timer (see test_mqtt_discovery.py)."""
    return True


@pytest.fixture(autouse=True)
async def _installed(hass, link, mqtt_mock, caplog):
    """The examples, two nodes and one Biscuit, in one Home Assistant."""
    config = deepcopy(EXAMPLE)  # which Home Assistant brings up to date in place
    packages = config.pop("homeassistant")["packages"]
    merged = await merge_packages_config(hass, config, packages)
    for domain in HELPERS:
        assert await async_setup_component(hass, domain, merged), domain
    for node in NODES:
        cfg = BridgeConfig()
        cfg.node.node_id = node
        # A name of its own: the ids do not follow it.
        cfg.node.name = f"Somebody's {node}"
        cfg.mqtt.tls = False
        cfg.mqtt.host = "127.0.0.1"
        publisher = MqttPublisher(cfg)
        publisher._publish = lambda topic, payload, **_: (  # type: ignore[method-assign]
            async_fire_mqtt_message(hass, topic, payload) or True
        )
        publisher._publish_discovery()
    entry = MockConfigEntry(domain=DOMAIN, title="Biscuit", data={CONF_ADDRESS: ADDRESS})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    about = tuple(f"homeassistant.components.{domain}" for domain in ("mqtt", *HELPERS))
    said = [r for r in caplog.records if r.name.startswith(("homeassistant.config", *about))]
    assert not [record.getMessage() for record in said if record.levelno >= logging.WARNING]
    yield
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _texts(node: object) -> Iterator[str]:
    """Every text in ``node`` that can name an entity: not the names of actions."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key not in ("service", "action") or not isinstance(value, str):
                yield from _texts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _texts(value)
    elif isinstance(node, str):
        yield node


def _named(node: object) -> set[str]:
    return {found for text in _texts(node) for found in ENTITY.findall(text)}


def _ids(hass) -> set[str]:
    """Every entity that Home Assistant has, those that are switched off among them."""
    return set(er.async_get(hass).entities) | set(hass.states.async_entity_ids())


def _sightings(hass) -> set[str]:
    """The sensors that say when a device or an access point was last heard."""
    found = {entity for entity in _ids(hass) if "last_bt" in entity or "last_wi_fi" in entity}
    assert len(found) == 2 * (len(NODES) + 1), found
    return found


async def test_every_entity_in_the_examples_exists(hass):
    ids = _ids(hass)
    named = _named(EXAMPLE) | _named(DASHBOARD)
    # So that a pattern of this test that finds nothing does not pass for "all there".
    assert {"input_select.biscuit_target_node", "sensor.biscuit_node_02_scan"} <= named
    assert "sensor.*last_wi_fi_ap*" in named
    for wanted in named:
        assert any(fnmatchcase(entity, wanted) for entity in ids), wanted


async def test_every_card_with_entities_shows_them(hass):
    """An entity that is switched off exists, and a card says it cannot be found."""
    cards = [card for view in DASHBOARD["views"] for card in view["cards"]]
    shown = _named([card for card in cards if card["type"] == "entities"])
    assert len(shown) > 10
    assert {entity for entity in shown if hass.states.get(entity) is None} == set()


async def test_the_card_with_the_last_sighting_says_what_was_heard(hass, link):
    registry = er.async_get(hass)
    ((entry,), (card,)) = (
        hass.config_entries.async_entries(DOMAIN),
        [c for v in DASHBOARD["views"] for c in v["cards"] if c.get("title") == "Heard last"],
    )
    text = Template(card["content"], hass)

    async def shown(*lines: bytes) -> str:
        for line in lines:
            link.client.send(line)
        entry.runtime_data._notify_listeners()
        await hass.async_block_till_done()
        return " ".join(text.async_render().split())

    assert await shown() == "No device, no network"
    for entity in _named(card):
        registry.async_update_entity(entity, disabled_by=None)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await entry.runtime_data.async_connect()
    device = b"DATA:BT:Tag,02:00:00:00:00:01,-60,BLE\n"
    network = b"DATA:AP:Example,02:00:00:00:00:02,6,-50,WPA2\n"
    assert await shown(device) == "Tag (-60 dBm), no network"
    assert await shown(network) == "Tag (-60 dBm), Example (-50 dBm)"


async def test_the_last_result_says_why_and_not_what_was_sent(hass):
    """The recorder keeps an entity's attributes, and what was sent can name a device."""
    topic, entity = "biscuit/node-01/cmd/result", "sensor.biscuit_last_command_result"
    done = {"command": "run", "ok": True, "error": None, "sent": "CMD:x:targets=02:00:00:00:00:01"}
    refused = {"command": "run", "ok": False, "error": "attacks_disabled", "state": {"scan": "x"}}
    for answer, state, why in ((done, "run ok", ""), (refused, "run fail", "attacks_disabled")):
        async_fire_mqtt_message(hass, topic, json.dumps(answer))
        await hass.async_block_till_done()
        shown = hass.states.get(entity)
        assert shown.state == state
        assert {k: v for k, v in shown.attributes.items() if k != "friendly_name"} == {"error": why}


@pytest.mark.parametrize("script", sorted(PACKAGE["script"]))
async def test_every_script_sends_the_app_a_command_that_it_knows(hass, mqtt_mock, script):
    mqtt_mock.async_publish.reset_mock()
    fields = PACKAGE["script"][script].get("fields", {})
    data = {name: field["example"] for name, field in fields.items()}
    await hass.services.async_call("script", script, data, blocking=True)
    (sent,) = mqtt_mock.async_publish.mock_calls
    topic, payload, *_ = sent.args
    assert topic == "biscuit/node-01/cmd"
    plan(read_command(payload.encode()))


async def test_history_leaves_out_when_something_was_last_heard_and_nothing_else(hass):
    recorder = RECORDER_SCHEMA({"recorder": EXAMPLE["recorder"]})["recorder"]
    logbook = LOGBOOK_SCHEMA({"logbook": EXAMPLE["logbook"]})["logbook"]
    for settings in (recorder, logbook):
        recorded = convert_include_exclude_filter(settings)
        assert {entity for entity in _ids(hass) if not recorded(entity)} == _sightings(hass)
        # The ids of an install from before 1.0.0-alpha.10: after the name of the node or
        # the Biscuit, and in an older Home Assistant without one, counted from two on.
        for old in ("attic_node_last_wi_fi_ap", "last_bt_observation", "last_wi_fi_ap_2"):
            assert not recorded(f"sensor.{old}")


async def test_the_nightly_purge_names_the_same_sensors(hass):
    (purge,) = (a for a in PACKAGE["automation"] if a["alias"] == PURGE)
    (action,) = purge["action"]
    assert action["service"] == "recorder.purge_entities"
    asked = SERVICE_PURGE_ENTITIES_SCHEMA(action["data"])
    assert asked["entity_globs"] == EXAMPLE["recorder"]["exclude"]["entity_globs"]
