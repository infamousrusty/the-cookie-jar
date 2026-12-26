"""The example configuration keeps the last sighting out of Home Assistant's history.

``homeassistant/configuration.yaml`` and its fleet package are read as Home
Assistant reads them, and their patterns are compared with the entities a real
core makes: the bridge's over MQTT and the integration's own.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fakes import ADDRESS
from homeassistant.components.recorder import CONFIG_SCHEMA
from homeassistant.components.recorder.services import SERVICE_PURGE_ENTITIES_SCHEMA
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entityfilter import convert_include_exclude_filter
from homeassistant.util.yaml import load_yaml_dict
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
)

from custom_components.biscuit_recon.const import CONF_ADDRESS, DOMAIN

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "bridge") not in sys.path:
    sys.path.insert(0, str(REPO / "bridge"))

from biscuit_bridge.config import BridgeConfig  # noqa: E402
from biscuit_bridge.mqtt_publisher import MqttPublisher  # noqa: E402

EXAMPLE = load_yaml_dict(str(REPO / "homeassistant/configuration.yaml"))
PURGE = "Biscuit - nightly observation purge"

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


@pytest.fixture(autouse=True)
def _mqtt(mqtt_mock):
    """Home Assistant's MQTT integration, set up on the harness's stand-in broker."""


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The MQTT integration's own housekeeping timer (see test_mqtt_discovery.py)."""
    return True


@pytest.fixture
async def sensors(hass, link) -> set[str]:
    """The entity id of every sensor the bridge and the integration make."""
    cfg = BridgeConfig()
    cfg.node.node_id = "node-01"
    cfg.mqtt.tls = False
    cfg.mqtt.host = "127.0.0.1"
    publisher = MqttPublisher(cfg)
    sent: list[tuple[str, str]] = []
    publisher._publish = lambda topic, payload, **_: sent.append((topic, payload)) or True  # type: ignore[method-assign]
    publisher._publish_discovery()
    for topic, payload in sent:
        async_fire_mqtt_message(hass, topic, payload)
    entry = MockConfigEntry(domain=DOMAIN, title="Biscuit", data={CONF_ADDRESS: ADDRESS})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield {e.entity_id for e in er.async_get(hass).entities.values() if e.domain == "sensor"}
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _sightings(sensors: set[str]) -> set[str]:
    """The sensors that show the last device or access point heard."""
    found = {entity for entity in sensors if "last_bt" in entity or "last_wi_fi" in entity}
    assert len(found) == 4, "two from the bridge and two from the integration"
    return found


async def test_history_leaves_out_the_last_sighting_and_nothing_else(sensors):
    recorder = CONFIG_SCHEMA({"recorder": EXAMPLE["recorder"]})["recorder"]
    recorded = convert_include_exclude_filter(recorder)
    assert {entity for entity in sensors if not recorded(entity)} == _sightings(sensors)
    # Older releases of Home Assistant leave the device out of the integration's ids and
    # number the second one. An entity keeps the id it was given.
    for old in ("last_bt_observation", "last_wi_fi_ap", "last_bt_observation_2"):
        assert not recorded(f"sensor.{old}")
    assert EXAMPLE["logbook"]["exclude"] == EXAMPLE["recorder"]["exclude"]


async def test_the_nightly_purge_names_the_same_sensors():
    automations = EXAMPLE["homeassistant"]["packages"]["biscuit_fleet"]["automation"]
    (purge,) = (automation for automation in automations if automation["alias"] == PURGE)
    (action,) = purge["action"]
    assert action["service"] == "recorder.purge_entities"
    asked = SERVICE_PURGE_ENTITIES_SCHEMA(action["data"])
    assert asked["entity_globs"] == EXAMPLE["recorder"]["exclude"]["entity_globs"]
