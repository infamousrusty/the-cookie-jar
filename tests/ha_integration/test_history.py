"""What Home Assistant keeps of a scan: a real core with its recorder, and its database read.

The recorder writes every state and every attribute of an entity to a database, for
ten days by default and in every backup. What a scan hears is other people's
devices, so none of it may get there, by the integration or over MQTT, not even
where the two "last" sensors are switched on and addresses are shown raw.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fakes import ADDRESS
from harness import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    async_wait_recording_done,
)
from homeassistant.components.recorder import get_instance
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import parse_yaml
from sqlalchemy import inspect, text

from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.identity import MacMode
from biscuit_bridge.mqtt_publisher import MqttPublisher
from biscuit_bridge.parser import parse_line
from biscuit_bridge.sighting import ACCESS_POINT, BLUETOOTH, Policy, sighting
from custom_components.the_cookie_jar.const import (
    CONF_ADDRESS,
    DOMAIN,
    OPT_MAC_MODE,
    UPDATE_COOLDOWN_SECONDS,
)

REPO = Path(__file__).resolve().parents[2]
NODE = "node-01"
DEVICES = 50
# The unique ids of the "last" sensors, by the kind of what they are about.
LAST = {
    DOMAIN: {BLUETOOTH: f"{ADDRESS}_bt", ACCESS_POINT: f"{ADDRESS}_ap"},
    "mqtt": {
        BLUETOOTH: f"biscuit_{NODE}_last_bt_observation",
        ACCESS_POINT: f"biscuit_{NODE}_last_wi_fi_ap",
    },
}
CANARY = "found by the search"

pytestmark = pytest.mark.usefixtures("mock_bluetooth")


@pytest.fixture(autouse=True)
def _private_config_dir(recorder_mock, hass, tmp_path):
    """As in conftest.py, but the recorder's own fixture has to come before the core."""
    hass.config.config_dir = str(tmp_path)


@pytest.fixture
def expected_lingering_timers() -> bool:
    """The MQTT integration's own housekeeping timer (see test_mqtt_discovery.py)."""
    return True


def _bluetooth(number: int) -> tuple[str, str, str]:
    address, name = f"02:B7:00:00:00:{number:02X}", f"Phone-{number:02d}-of-somebody"
    return f"DATA:BT:{name},{address},-60,BLE", address, name


def _network(number: int) -> tuple[str, str, str]:
    address, name = f"02:A9:00:00:00:{number:02X}", f"Network-{number:02d}-of-somebody"
    return f"DATA:AP:{name},{address},6,-50,WPA2", address, name


HEARD = [_bluetooth(n) if n % 2 else _network(n) for n in range(DEVICES)]


@pytest.fixture
def switched_on(hass) -> dict[str, dict[str, str]]:
    """The "last" sensors, enabled and with ids of their own, as somebody may have them."""
    registry = er.async_get(hass)
    return {
        platform: {
            kind: registry.async_get_or_create(
                "sensor", platform, unique_id, suggested_object_id=f"my_{platform}_{kind}"
            ).entity_id
            for kind, unique_id in ids.items()
        }
        for platform, ids in LAST.items()
    }


@pytest.fixture
async def integration(hass, link) -> MockConfigEntry:
    """A Biscuit whose addresses are shown raw, connected."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Biscuit",
        data={CONF_ADDRESS: ADDRESS},
        options={OPT_MAC_MODE: MacMode.RAW.value},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.async_connect()
    yield entry
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
async def bridge(hass, mqtt_mock):
    """The app's own publisher, with this core as the only one that listens."""
    cfg = BridgeConfig()
    cfg.node.node_id = NODE
    cfg.mqtt.tls = False
    cfg.mqtt.host = "127.0.0.1"
    publisher = MqttPublisher(cfg)

    def deliver(topic: str, payload: str, **_: object) -> bool:
        async_fire_mqtt_message(hass, topic, payload)
        return True

    publisher._publish = deliver  # type: ignore[method-assign]
    publisher._publish_discovery()
    await hass.async_block_till_done()
    deliver(publisher.status_topic, "online")
    await hass.async_block_till_done()
    return publisher


async def _settle(hass) -> None:
    """Let the integration's update cool-down elapse, so that its entities are written."""
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=UPDATE_COOLDOWN_SECONDS + 0.1)
    )
    await hass.async_block_till_done()


async def _database(hass) -> tuple[str, dict[str, list[str]]]:
    """Every value of every table, as text, and the states of each entity in order."""

    def read() -> tuple[str, dict[str, list[str]]]:
        with get_instance(hass).engine.connect() as connection:
            everything = []
            for table in inspect(connection).get_table_names():
                for row in connection.execute(text(f'SELECT * FROM "{table}"')):
                    everything += [
                        value.decode("latin-1") if isinstance(value, bytes) else str(value)
                        for value in row
                    ]
            states: dict[str, list[str]] = {}
            for entity, state in connection.execute(
                text(
                    "SELECT m.entity_id, s.state FROM states s JOIN states_meta m "
                    "ON m.metadata_id = s.metadata_id ORDER BY s.state_id"
                )
            ):
                states.setdefault(entity, []).append(state)
        return "\n".join(everything).lower(), states

    await async_wait_recording_done(hass)
    return await get_instance(hass).async_add_executor_job(read)


async def test_a_scan_leaves_none_of_what_it_heard_in_the_database(
    hass, switched_on, link, integration, bridge
):
    policy = Policy(mac_mode=MacMode.RAW, mac_hash_key=b"", min_rssi=-120, ref_key=b"r" * 16)
    integrations, bridges = switched_on[DOMAIN], switched_on["mqtt"]
    for number, (line, address, name) in enumerate(HEARD):
        kind = BLUETOOTH if number % 2 else ACCESS_POINT
        link.client.send(f"{line}\n".encode())
        await _settle(hass)
        bridge.publish_sighting(sighting(parse_line(line), policy))
        await hass.async_block_till_done()
        # Whoever switched the integration's sensor on sees it there and then.
        shown = hass.states.get(integrations[kind]).attributes
        assert {address, name} <= {str(value) for value in shown.values()}
        assert name not in str(hass.states.get(bridges[kind]).as_dict())
    hass.states.async_set("sensor.canary", "on", {"name": CANARY})

    kept, states = await _database(hass)

    # That there is something to find it in, and that the search would.
    assert CANARY in kept
    for entity in (*integrations.values(), *bridges.values()):
        times = [state for state in states[entity] if state not in ("unknown", "unavailable")]
        assert times and all(datetime.fromisoformat(state).tzinfo for state in times), entity
    for _line, address, name in HEARD:
        for said in (address, address.replace(":", ""), name):
            assert said.lower() not in kept


def _documented_purge() -> dict:
    """The action that docs/legal-compliance.md gives for the history from before."""
    page = (REPO / "docs" / "legal-compliance.md").read_text(encoding="utf-8")
    section = page.split("### History from before 1.0.0-alpha.10\n")[1].split("\n### ")[0]
    return parse_yaml(section.split("```yaml\n")[1].split("```")[0])


@pytest.mark.parametrize(
    "entity",
    [
        "sensor.last_bt_observation",
        "sensor.last_wi_fi_ap_2",
        "sensor.attic_node_last_wi_fi_ap",
        # The Biscuit's own words about an error stood here.
        "binary_sensor.connectivity",
        "sensor.biscuit_last_command_result",
    ],
)
async def test_the_documented_purge_clears_what_was_kept_before(hass, entity):
    """The entities of 1.0.0-alpha.9 and before."""
    hass.states.async_set(entity, "Example", {"said": "near 02:00:00:00:00:01"})
    hass.states.async_set("binary_sensor.other_connectivity", "Unrelated")
    kept, states = await _database(hass)
    assert states[entity] == ["Example"] and "02:00:00:00:00:01" in kept
    hass.states.async_remove(entity)

    purge = _documented_purge()
    domain, action = purge["action"].split(".")
    await hass.services.async_call(domain, action, purge["data"], blocking=True)

    kept, states = await _database(hass)
    assert "example" not in kept and "02:00:00:00:00:01" not in kept
    assert "Example" not in states.get(entity, [])
    assert states["binary_sensor.other_connectivity"] == ["Unrelated"]


async def test_when_something_was_last_heard_is_shown_to_whoever_switches_it_on(
    hass, integration, bridge
):
    ours = [e for e in er.async_get(hass).entities.values() if e.platform in (DOMAIN, "mqtt")]
    off = {e.unique_id: e for e in ours if e.disabled_by}
    assert set(off) == {unique_id for ids in LAST.values() for unique_id in ids.values()}
    for entry in off.values():
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entry.entity_id) is None
