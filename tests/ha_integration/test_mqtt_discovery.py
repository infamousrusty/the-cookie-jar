"""The bridge's MQTT discovery messages, read by a real Home Assistant.

The bridge's unit tests can only check that the discovery payloads have the
shape their author expected. Whether Home Assistant accepts them, and what the
entities then show, is decided by Home Assistant's own MQTT integration, so
that is what reads them here: the messages the bridge would publish are fed to
the test core's broker stand-in, byte for byte.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from harness import async_fire_mqtt_message
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

BRIDGE = Path(__file__).resolve().parents[2] / "bridge"
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from biscuit_bridge import receiver_entities, receiver_senders  # noqa: E402
from biscuit_bridge.config import BridgeConfig  # noqa: E402
from biscuit_bridge.link import LinkState  # noqa: E402
from biscuit_bridge.mqtt_publisher import MqttPublisher  # noqa: E402

BASE = "biscuit/node-01"
BRIDGE_STATUS = f"{BASE}/status"
RECEIVER_STATUS = f"{BASE}/receiver/status"
RECEIVER_STATE = f"{BASE}/receiver/state"

STATUS = {
    "uptime_seconds": 120,
    "sources": 2,
    "accepted_since_start": 7,
    "replayed_since_start": 1,
    "archive_bytes": 524_288_000,
    "index_bytes": 1_572_864_000,
    "max_archive_bytes": 8_589_934_592,
    "uploads": 41,
    "observations": 123_456,
    "integrity_warnings": 0,
    "retention_days": 14,
    "quarantine_days": 14,
    "quarantined": 3,
    "open_findings": 4,
    "open_findings_high": 1,
}


@pytest.fixture(autouse=True)
def _mqtt(mqtt_mock):
    """Home Assistant's MQTT integration, set up on the harness's stand-in broker."""


@pytest.fixture
def expected_lingering_timers() -> bool:
    """Allow the MQTT integration's own housekeeping timer to outlive a test.

    It is ended by the broker socket closing, which a stand-in broker never
    does. Home Assistant's own MQTT tests are exempted the same way; nothing
    in this repository starts a timer here.
    """
    return True


def _published(*, receiver: bool, node_id: str = "node-01") -> list[tuple[str, str]]:
    """Every (topic, payload) the bridge publishes when the broker accepts it."""
    cfg = BridgeConfig()
    cfg.node.node_id = node_id
    cfg.node.name = "Attic node"
    # Nothing connects here: the publisher is only asked what it would send.
    # Plain MQTT is accepted for a broker on this machine only, and the
    # publisher checks that when it is built, so name it by address: the
    # harness refuses name lookups.
    cfg.mqtt.tls = False
    cfg.mqtt.host = "127.0.0.1"
    cfg.receiver.admin_socket = "/run/wardrive-receiver/admin.sock" if receiver else None
    publisher = MqttPublisher(cfg)
    sent: list[tuple[str, str]] = []

    def record(topic: str, payload: str, qos: int = 0, retain: bool = False) -> bool:
        assert retain and qos == 1, f"{topic} must be retained at QoS 1"
        sent.append((topic, payload))
        return True

    publisher._publish = record  # type: ignore[method-assign]
    publisher._publish_discovery()
    return sent


async def _feed(hass: HomeAssistant, messages: list[tuple[str, str]]) -> None:
    for topic, payload in messages:
        async_fire_mqtt_message(hass, topic, payload)
    await hass.async_block_till_done()


def _entity_id(hass: HomeAssistant, platform: str, unique_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(platform, "mqtt", unique_id)


async def test_home_assistant_accepts_every_discovery_message(hass):
    messages = _published(receiver=True)
    await _feed(hass, messages)

    announced = {topic: json.loads(payload) for topic, payload in messages if payload}
    assert len(announced) == 7 + 2 + len(receiver_entities.SENSORS)
    for topic, config in announced.items():
        made = _entity_id(hass, topic.split("/")[1], config["unique_id"])
        assert made == config["default_entity_id"], f"{topic} was not turned into that entity"


@pytest.mark.parametrize("node_id", ["Attic__Node-01_", "A" * 64])
async def test_an_entity_gets_its_id_whatever_the_node_is_called(hass, node_id):
    announced = [json.loads(p) for _, p in _published(receiver=False, node_id=node_id) if p]
    await _feed(hass, _published(receiver=False, node_id=node_id))
    made = {e.unique_id: e.entity_id for e in er.async_get(hass).entities.values()}
    assert made == {config["unique_id"]: config["default_entity_id"] for config in announced}


async def test_an_entity_that_is_there_already_keeps_its_id(hass):
    er.async_get(hass).async_get_or_create(
        "sensor", "mqtt", "biscuit_node-01_scan", suggested_object_id="what_it_does"
    )
    await _feed(hass, _published(receiver=False))
    assert _entity_id(hass, "sensor", "biscuit_node-01_scan") == "sensor.what_it_does"


async def test_an_entity_that_was_gone_in_between_comes_back_with_the_documented_id(hass):
    """Home Assistant's own rule for one that was withdrawn (docs/mqtt-topics.md)."""
    er.async_get(hass).async_get_or_create(
        "sensor", "mqtt", "biscuit_node-01_receiver_uploads", suggested_object_id="my_uploads"
    )
    ids = []
    for receiver in (True, False, True):
        await _feed(hass, _published(receiver=receiver))
        ids.append(_entity_id(hass, "sensor", "biscuit_node-01_receiver_uploads"))
    assert ids == ["sensor.my_uploads", None, "sensor.biscuit_node_01_receiver_uploads"]


async def test_what_showed_the_last_sighting_goes_when_the_app_is_updated(hass, caplog):
    """The entity of 1.0.0-alpha.9, in a Home Assistant that runs on meanwhile."""
    topic = f"{BASE}/observation/ap"
    before = {
        "name": "Last Wi-Fi AP",
        "unique_id": "biscuit_node-01_ap",
        "state_topic": topic,
        "value_template": "{{ value_json.ssid | default('(hidden)') }}",
        "json_attributes_topic": topic,
        "availability_topic": BRIDGE_STATUS,
        "device": {"identifiers": ["biscuit_node-01"], "name": "Attic node"},
    }
    heard = json.dumps({"ssid": "Example", "ts": "2026-12-13T07:00:00.000+00:00"})
    await _feed(hass, [("homeassistant/sensor/biscuit_node-01/ap/config", json.dumps(before))])
    await _feed(hass, [(BRIDGE_STATUS, "online"), (topic, heard)])
    entity = _entity_id(hass, "sensor", "biscuit_node-01_ap")
    assert hass.states.get(entity).state == "Example"

    caplog.clear()
    await _feed(hass, _published(receiver=False))
    await _feed(hass, [(BRIDGE_STATUS, "online"), (topic, heard)])

    assert _entity_id(hass, "sensor", "biscuit_node-01_ap") is None
    assert "Example" not in str([state.as_dict() for state in hass.states.async_all()])
    assert "Example" not in "".join(r.getMessage() for r in caplog.records if r.levelno > 10)


async def test_home_assistant_shows_every_state_of_the_link(hass):
    """An enum sensor refuses a state that is not among its options."""
    await _feed(hass, _published(receiver=False))
    entity = _entity_id(hass, "sensor", "biscuit_node-01_biscuit_link")
    for state in LinkState:
        await _feed(hass, [(BRIDGE_STATUS, "online"), ("biscuit/node-01/link", state.value)])
        assert hass.states.get(entity).state == state


async def test_receiver_entities_show_the_published_numbers(hass):
    await _feed(hass, _published(receiver=True))
    state = receiver_entities.state_from_status(STATUS)
    assert state is not None

    ids = {
        spec.key: _entity_id(hass, "sensor", f"biscuit_node-01_receiver_{spec.key}")
        for spec in receiver_entities.SENSORS
    }
    running = _entity_id(hass, "binary_sensor", "biscuit_node-01_receiver_running")
    assert running and all(ids.values())

    # Nothing has said that either side is up yet.
    assert hass.states.get(ids["uploads"]).state == STATE_UNAVAILABLE

    await _feed(
        hass,
        [
            (BRIDGE_STATUS, "online"),
            (RECEIVER_STATUS, "online"),
            (RECEIVER_STATE, json.dumps(state)),
        ],
    )
    shown = {key: hass.states.get(entity_id).state for key, entity_id in ids.items()}
    assert shown == {
        "uploads": "41",
        "observations": "123456",
        "nodes": "2",
        "archive_bytes": "524288000",
        "open_findings": "4",
        "open_findings_high": "1",
        "archive_used_percent": "24.4",
        "quarantined": "3",
        "integrity_warnings": "0",
        "accepted_since_start": "7",
    }
    assert hass.states.get(running).state == STATE_ON

    size = hass.states.get(ids["archive_bytes"])
    assert size.attributes["device_class"] == "data_size"
    assert size.attributes["unit_of_measurement"] == "B"
    assert size.attributes["state_class"] == "measurement"
    assert hass.states.get(ids["archive_used_percent"]).attributes["unit_of_measurement"] == "%"
    assert (
        hass.states.get(ids["accepted_since_start"]).attributes["state_class"] == "total_increasing"
    )
    assert hass.states.get(running).attributes["device_class"] == "running"

    registry = er.async_get(hass)
    categories = {
        key: registry.async_get(entity_id).entity_category for key, entity_id in ids.items()
    }
    assert {
        key for key, category in categories.items() if category is EntityCategory.DIAGNOSTIC
    } == {
        "quarantined",
        "integrity_warnings",
        "accepted_since_start",
    }


async def test_the_retention_problem_sensor_is_on_off_or_unknown(hass):
    """A retention run that did not finish is something to alert on.

    Before the receiver has run retention at all, the state is null: Home
    Assistant must show that as unknown, not as "no problem".
    """
    await _feed(hass, _published(receiver=True))
    problem = _entity_id(hass, "binary_sensor", "biscuit_node-01_receiver_retention_problem")
    assert problem

    def state_with(**reported: int) -> str:
        return json.dumps(receiver_entities.state_from_status({**STATUS, **reported}))

    await _feed(
        hass,
        [(BRIDGE_STATUS, "online"), (RECEIVER_STATUS, "online"), (RECEIVER_STATE, state_with())],
    )
    assert hass.states.get(problem).state == STATE_UNKNOWN
    await _feed(hass, [(RECEIVER_STATE, state_with(retention_incomplete=1))])
    assert hass.states.get(problem).state == STATE_ON
    await _feed(hass, [(RECEIVER_STATE, state_with(retention_incomplete=0))])
    assert hass.states.get(problem).state == STATE_OFF
    await _feed(hass, [(RECEIVER_STATE, state_with())])
    assert hass.states.get(problem).state == STATE_UNKNOWN

    shown = hass.states.get(problem)
    assert shown.attributes["device_class"] == "problem"
    assert shown.attributes["friendly_name"] == "Attic node upload receiver Retention problem"
    entry = er.async_get(hass).async_get(problem)
    assert entry.entity_category is EntityCategory.DIAGNOSTIC

    await _feed(hass, [(RECEIVER_STATUS, "offline")])
    assert hass.states.get(problem).state == STATE_UNAVAILABLE


async def test_receiver_entities_need_both_the_bridge_and_the_receiver(hass):
    await _feed(hass, _published(receiver=True))
    state = json.dumps(receiver_entities.state_from_status(STATUS))
    uploads = _entity_id(hass, "sensor", "biscuit_node-01_receiver_uploads")
    running = _entity_id(hass, "binary_sensor", "biscuit_node-01_receiver_running")
    await _feed(
        hass, [(BRIDGE_STATUS, "online"), (RECEIVER_STATUS, "online"), (RECEIVER_STATE, state)]
    )
    assert hass.states.get(uploads).state == "41"

    # The receiver stops answering: its numbers are no longer shown as current.
    await _feed(hass, [(RECEIVER_STATUS, "offline")])
    assert hass.states.get(uploads).state == STATE_UNAVAILABLE
    assert hass.states.get(running).state == STATE_OFF

    await _feed(hass, [(RECEIVER_STATUS, "online")])
    assert hass.states.get(uploads).state == "41"

    # The bridge goes (its Last Will): nothing can vouch for the receiver.
    await _feed(hass, [(BRIDGE_STATUS, "offline")])
    assert hass.states.get(uploads).state == STATE_UNAVAILABLE
    assert hass.states.get(running).state == STATE_UNAVAILABLE


async def test_receiver_is_its_own_device_behind_the_bridge(hass):
    await _feed(hass, _published(receiver=True))
    devices = dr.async_get(hass)
    (entry,) = hass.config_entries.async_entries("mqtt")
    by_identifier = {
        identifier: device
        for device in dr.async_entries_for_config_entry(devices, entry.entry_id)
        for domain, identifier in device.identifiers
        if domain == "mqtt"
    }
    bridge = by_identifier.get("biscuit_node-01")
    receiver = by_identifier.get("biscuit_node-01_receiver")
    assert bridge is not None and receiver is not None
    assert receiver.via_device_id == bridge.id
    assert receiver.name == "Attic node upload receiver"

    running = _entity_id(hass, "binary_sensor", "biscuit_node-01_receiver_running")
    assert hass.states.get(running).attributes["friendly_name"] == (
        "Attic node upload receiver Running"
    )


async def test_switching_the_receiver_off_removes_its_entities(hass):
    await _feed(hass, _published(receiver=True))
    uploads = "biscuit_node-01_receiver_uploads"
    assert _entity_id(hass, "sensor", uploads)

    cleared = _published(receiver=False)
    assert (RECEIVER_STATE, "") in cleared and (RECEIVER_STATUS, "") in cleared
    await _feed(hass, cleared)

    assert _entity_id(hass, "sensor", uploads) is None
    assert _entity_id(hass, "binary_sensor", "biscuit_node-01_receiver_running") is None
    # The bridge's own entities are untouched.
    assert _entity_id(hass, "binary_sensor", "biscuit_node-01_link")


@pytest.mark.parametrize("receiver", [True, False])
async def test_a_start_without_earlier_entities_is_harmless(hass, receiver):
    # Clearing topics that were never set must not create or break anything.
    await _feed(hass, _published(receiver=False))
    await _feed(hass, _published(receiver=receiver))
    present = _entity_id(hass, "sensor", "biscuit_node-01_receiver_uploads") is not None
    assert present is receiver


def _event_entity_published() -> list[tuple[str, str]]:
    """What the bridge sends when the receiver reports first-seen events on."""
    cfg = BridgeConfig()
    cfg.node.node_id = "node-01"
    cfg.node.name = "Attic node"
    cfg.mqtt.tls = False
    cfg.mqtt.host = "127.0.0.1"
    cfg.receiver.admin_socket = "/run/wardrive-receiver/admin.sock"
    publisher = MqttPublisher(cfg)
    sent: list[tuple[str, str]] = []

    def record(topic: str, payload: str, qos: int = 0, retain: bool = False) -> bool:
        sent.append((topic, payload))
        return True

    publisher._publish = record  # type: ignore[method-assign]
    publisher.publish_receiver_events_entity(True)
    publisher.publish_receiver_event(EVENT)
    publisher.publish_receiver_event({"event_type": "devices_omitted", "count": 4})
    publisher.publish_receiver_events_entity(False)
    return sent


EVENT = {
    "event_type": "device_detected",
    "device_key": "ab" * 10,
    "technology": "WIFI",
    "radio_type": "WIFI",
    "detection_category": "WIFI_ACCESS_POINT",
    "vendor_name": "Example Vendor",
    "rssi": -58,
    "observed_at": "2026-10-12T00:01:00",
}


async def test_first_seen_events_become_events_of_one_entity(hass):
    announce, device_event, omitted, withdraw = _event_entity_published()
    await _feed(hass, [announce])
    entity = _entity_id(hass, "event", "biscuit_node-01_receiver_first_seen")
    assert entity is not None
    assert hass.states.get(entity).state == STATE_UNAVAILABLE

    await _feed(hass, [(BRIDGE_STATUS, "online"), (RECEIVER_STATUS, "online")])
    assert hass.states.get(entity).state == "unknown"  # no event yet
    shown = hass.states.get(entity)
    assert shown.attributes["event_types"] == ["device_detected", "devices_omitted"]
    assert shown.attributes["friendly_name"] == "Attic node upload receiver New device seen"

    await _feed(hass, [device_event])
    shown = hass.states.get(entity)
    assert shown.state not in ("unknown", STATE_UNAVAILABLE)  # the time of the event
    assert shown.attributes["event_type"] == "device_detected"
    assert shown.attributes["device_key"] == EVENT["device_key"]
    assert shown.attributes["rssi"] == -58
    assert "mac" not in shown.attributes and "ssid" not in shown.attributes

    await _feed(hass, [omitted])
    shown = hass.states.get(entity)
    assert shown.attributes["event_type"] == "devices_omitted"
    assert shown.attributes["count"] == 4
    assert "device_key" not in shown.attributes

    # Switched off: the empty retained config removes the entity.
    assert withdraw[1] == ""
    await _feed(hass, [withdraw])
    assert _entity_id(hass, "event", "biscuit_node-01_receiver_first_seen") is None


SENDER = "0123456789abcdef"
SENDER_STATE = {
    "state": "connected",
    "last_data": "2026-10-12T00:01:00+00:00",
    "open_findings": 1,
    **dict.fromkeys(receiver_senders.GROUPS, 0),
    "networks": 12,
}
FINDING = {
    "event_type": "finding",
    "rule": "wifi.open-twin",
    "title": "Open network with the name of a protected one",
    "verdict": "suspicious",
    "severity": "medium",
    "impact": "high",
    "quality": "scan",
    "confidence_percent": 45,
    "sender": "Van",
    "received_at": "2026-10-12T00:01:00+00:00",
}


def _senders_published(*calls) -> list[tuple[str, str]]:
    cfg = BridgeConfig()
    cfg.node.name = "Attic node"
    cfg.mqtt.tls = False
    cfg.mqtt.host = "127.0.0.1"
    publisher = MqttPublisher(cfg)
    sent: list[tuple[str, str]] = []

    def record(topic: str, payload: str, qos: int = 0, retain: bool = False) -> bool:
        sent.append((topic, payload))
        return True

    publisher._publish = record  # type: ignore[method-assign]
    for name, *args in calls:
        getattr(publisher, name)(*args)
    return sent


async def test_a_sender_is_a_device_with_all_its_entities(hass):
    await _feed(hass, _published(receiver=True))
    await _feed(hass, _senders_published(("publish_sender", SENDER, "Van")))
    await _feed(hass, [(BRIDGE_STATUS, "online"), (RECEIVER_STATUS, "online")])
    await _feed(hass, _senders_published(("publish_sender_state", SENDER, SENDER_STATE)))
    shown = {}
    for key in SENDER_STATE:
        entity = _entity_id(hass, "sensor", f"biscuit_node-01_sender_{SENDER}_{key}")
        assert entity is not None, key
        shown[key] = hass.states.get(entity)
    assert {key: one.state for key, one in shown.items()} == {
        key: str(value) for key, value in SENDER_STATE.items()
    }
    # The id is made of the name that somebody gave the sender.
    assert shown["networks"].entity_id == "sensor.van_networks"
    assert shown["state"].attributes["options"] == list(receiver_senders.STATES)
    registry = dr.async_get(hass)
    van = registry.async_get(er.async_get(hass).async_get(shown["state"].entity_id).device_id)
    assert van.name == "Van"
    assert registry.async_get(van.via_device_id).name == "Attic node upload receiver"

    # Nothing is known of it yet.
    waiting = {**SENDER_STATE, "state": "nothing sent yet", "last_data": None}
    await _feed(hass, _senders_published(("publish_sender_state", SENDER, waiting)))
    assert hass.states.get(shown["last_data"].entity_id).state == STATE_UNKNOWN

    # The receiver does not answer.
    await _feed(hass, [(RECEIVER_STATUS, "offline")])
    assert hass.states.get(shown["state"].entity_id).state == STATE_UNAVAILABLE

    # Another name, and the entities stay the same ones.
    await _feed(hass, _senders_published(("publish_sender", SENDER, "Lorry")))
    assert registry.async_get(van.id).name == "Lorry"
    assert hass.states.get("sensor.van_networks") is not None

    # Taken back, all of it goes.
    await _feed(hass, _senders_published(("publish_sender", SENDER, None)))
    assert registry.async_get(van.id) is None
    assert _entity_id(hass, "sensor", f"biscuit_node-01_sender_{SENDER}_state") is None


async def test_new_findings_become_events_of_one_entity(hass):
    await _feed(hass, _senders_published(("publish_findings_entity", True)))
    await _feed(hass, [(BRIDGE_STATUS, "online"), (RECEIVER_STATUS, "online")])
    entity = _entity_id(hass, "event", "biscuit_node-01_receiver_finding")
    assert entity == "event.biscuit_node_01_receiver_finding"
    await _feed(hass, _senders_published(("publish_finding", FINDING)))
    shown = hass.states.get(entity)
    assert {name: shown.attributes[name] for name in FINDING} == FINDING
    omitted = {"event_type": "findings_omitted", "count": 2}
    await _feed(hass, _senders_published(("publish_finding", omitted)))
    assert hass.states.get(entity).attributes["count"] == 2
    await _feed(hass, _senders_published(("publish_findings_entity", False)))
    assert _entity_id(hass, "event", "biscuit_node-01_receiver_finding") is None
