"""What the bridge announces to Home Assistant: which entities, and under which ids.

Dashboards, automations and Home Assistant's own history go by these ids, so they are
written out here by hand. That Home Assistant takes the messages and gives the entities
these ids is tested in ``tests/ha_integration/test_mqtt_discovery.py``.
"""

from __future__ import annotations

import json

import pytest

from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.mqtt_publisher import MqttPublisher, default_entity_id

ENTITIES = {
    "biscuit_node-01_last_bt_observation": "sensor.biscuit_node_01_last_bt_observation",
    "biscuit_node-01_last_wi_fi_ap": "sensor.biscuit_node_01_last_wi_fi_ap",
    "biscuit_node-01_broker_connection": "sensor.biscuit_node_01_broker_connection",
    "biscuit_node-01_connected": "sensor.biscuit_node_01_connected",
    "biscuit_node-01_biscuit_link": "sensor.biscuit_node_01_biscuit_link",
    "biscuit_node-01_scan": "sensor.biscuit_node_01_scan",
    "biscuit_node-01_link": "binary_sensor.biscuit_node_01_link",
}
OF_THE_RECEIVER = {
    "biscuit_node-01_receiver_running": "binary_sensor.biscuit_node_01_receiver_running",
    "biscuit_node-01_receiver_retention_problem": (
        "binary_sensor.biscuit_node_01_receiver_retention_problem"
    ),
    "biscuit_node-01_receiver_first_seen": "event.biscuit_node_01_receiver_first_seen",
} | {
    f"biscuit_node-01_receiver_{key}": f"sensor.biscuit_node_01_receiver_{key}"
    for key in (
        "uploads",
        "observations",
        "nodes",
        "archive_bytes",
        "archive_used_percent",
        "quarantined",
        "integrity_warnings",
        "accepted_since_start",
        "open_findings",
        "open_findings_high",
    )
}


@pytest.fixture(params=["homeassistant", "a/prefix/of/its/own"])
def sent(request) -> dict[str, str]:
    """Topic -> message of everything the bridge announces, by topic below the prefix."""
    cfg = BridgeConfig()
    cfg.node.node_id = "node-01"
    cfg.node.discovery_prefix = request.param
    cfg.mqtt.tls = False
    cfg.mqtt.host = "127.0.0.1"
    cfg.receiver.admin_socket = "/run/wardrive-receiver/admin.sock"
    publisher = MqttPublisher(cfg)
    messages: dict[str, str] = {}

    def record(topic: str, payload: str, qos: int = 0, retain: bool = False) -> bool:
        assert retain and qos == 1
        messages[topic.removeprefix(f"{request.param}/")] = payload
        return True

    publisher._publish = record  # type: ignore[method-assign]
    publisher._publish_discovery()
    publisher.publish_receiver_events_entity(True)
    return messages


def test_these_are_the_entities_and_their_ids(sent):
    configs = [json.loads(payload) for payload in sent.values() if payload]
    asked = {config["unique_id"]: config["default_entity_id"] for config in configs}
    assert asked == ENTITIES | OF_THE_RECEIVER


@pytest.mark.parametrize(("key", "topic"), [("last_bt_observation", "bt"), ("last_wi_fi_ap", "ap")])
def test_a_last_sensor_says_when_and_never_what(sent, key, topic):
    config = json.loads(sent[f"sensor/biscuit_node-01/{key}/config"])
    assert config["state_topic"] == f"biscuit/node-01/observation/{topic}"
    assert config["value_template"] == "{{ value_json.ts }}"
    assert config["device_class"] == "timestamp"
    assert config["enabled_by_default"] is False
    assert not [option for option in config if "attributes" in option]


def test_the_entities_that_said_what_are_withdrawn(sent):
    assert [topic for topic, payload in sent.items() if not payload] == [
        "sensor/biscuit_node-01/bt/config",
        "sensor/biscuit_node-01/ap/config",
    ]


@pytest.mark.parametrize(
    ("unique_id", "entity"),
    [
        ("biscuit_node-01_scan", "sensor.biscuit_node_01_scan"),
        ("biscuit_Attic--NODE__1_scan", "sensor.biscuit_attic_node_1_scan"),
    ],
)
def test_an_id_has_what_home_assistant_allows(unique_id, entity):
    assert default_entity_id("sensor", unique_id) == entity
