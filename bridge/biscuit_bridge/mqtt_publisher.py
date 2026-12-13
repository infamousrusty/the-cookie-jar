"""MQTT publishing with Home Assistant discovery and a defined topic tree.

Topic layout (see docs/mqtt-topics.md for the authoritative schema):

    biscuit/<node_id>/status                 availability: "online"/"offline"
    biscuit/<node_id>/telemetry              link + MCU health (JSON)
    biscuit/<node_id>/observation/bt         BLE/Classic observations (JSON)
    biscuit/<node_id>/observation/wifi       Wi-Fi observations (JSON, future)
    biscuit/<node_id>/cmd                     commands HA -> node (JSON)
    biscuit/<node_id>/cmd/result             command acknowledgements node -> HA

Discovery configs are published retained under the HA discovery prefix so
entities survive a Home Assistant restart. A Last Will on ``status`` marks the
node offline if the bridge dies.

Transport is MQTT over TLS by default; see ``config.py`` for the refusal to run
without certificate verification.
"""

from __future__ import annotations

import json
import re
import ssl
from typing import Optional

import paho.mqtt.client as mqtt

from .config import BridgeConfig
from .parser import APObservation, BTObservation, STAObservation, Telemetry

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def slugify(value: str) -> str:
    """Make an attacker-controlled string safe for use in a topic/id segment."""
    value = _SLUG_RE.sub("_", value.strip())
    return value[:64] or "unknown"


class MqttPublisher:
    def __init__(self, cfg: BridgeConfig):
        self.cfg = cfg
        self.base = f"{cfg.node.base_topic}/{slugify(cfg.node.node_id)}"
        self.status_topic = f"{self.base}/status"
        self.cmd_topic = f"{self.base}/cmd"
        self._client = mqtt.Client(
            client_id=f"biscuit-bridge-{slugify(cfg.node.node_id)}",
            protocol=mqtt.MQTTv5,
        )
        self._client.username_pw_set(cfg.mqtt.username, cfg.mqtt.password)
        self._client.will_set(self.status_topic, "offline", qos=1, retain=True)
        if cfg.mqtt.tls:
            self._configure_tls()
        self._on_command = None  # set by run loop

    def _configure_tls(self) -> None:
        ctx = ssl.create_default_context(cafile=self.cfg.mqtt.ca_cert)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if self.cfg.mqtt.client_cert and self.cfg.mqtt.client_key:
            ctx.load_cert_chain(self.cfg.mqtt.client_cert, self.cfg.mqtt.client_key)
        # Hostname + chain verification stay on; config.validate() forbids
        # disabling them.
        self._client.tls_set_context(ctx)

    def set_command_handler(self, handler) -> None:
        self._on_command = handler

    def connect(self) -> None:
        self._client.on_connect = self._handle_connect
        self._client.on_message = self._handle_message
        self._client.connect(self.cfg.mqtt.host, self.cfg.mqtt.port, keepalive=30)
        self._client.loop_start()

    def disconnect(self) -> None:
        try:
            self._client.publish(self.status_topic, "offline", qos=1, retain=True)
        finally:
            self._client.loop_stop()
            self._client.disconnect()

    # -- callbacks ---------------------------------------------------------

    def _handle_connect(self, client, userdata, flags, reason_code, properties=None):
        client.publish(self.status_topic, "online", qos=1, retain=True)
        client.subscribe(self.cmd_topic, qos=1)
        self._publish_discovery()

    def _handle_message(self, client, userdata, msg):
        if self._on_command is None:
            return
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = {"raw": msg.payload[:128].decode("latin-1", "replace")}
        self._on_command(payload)

    # -- publishing --------------------------------------------------------

    def publish_observation(self, obs: BTObservation, display_id: str) -> None:
        topic = f"{self.base}/observation/bt"
        self._client.publish(
            topic,
            json.dumps(
                {
                    "id": display_id,
                    "name": obs.name,
                    "rssi": obs.rssi,
                    "type": obs.dev_type,
                    "ts": obs.observed_at,
                }
            ),
            qos=0,
        )

    def publish_ap(self, obs: APObservation) -> None:
        self._client.publish(
            f"{self.base}/observation/ap",
            json.dumps(
                {
                    "ssid": obs.ssid,
                    "bssid": obs.bssid,
                    "channel": obs.channel,
                    "band": obs.band,
                    "rssi": obs.rssi,
                    "security": obs.security,
                    "ts": obs.observed_at,
                }
            ),
            qos=0,
        )

    def publish_sta(self, obs: STAObservation) -> None:
        self._client.publish(
            f"{self.base}/observation/sta",
            json.dumps(
                {
                    "mac": obs.mac,
                    "rssi": obs.rssi,
                    "fields": list(obs.fields),
                    "ts": obs.observed_at,
                }
            ),
            qos=0,
        )

    def publish_devices(self, devices: list) -> None:
        """Retained list of Biscuit devices discovered in range."""
        self._client.publish(
            f"{self.base}/devices",
            json.dumps({"devices": devices}),
            qos=1,
            retain=True,
        )

    def publish_connected(self, address: str) -> None:
        self._client.publish(
            f"{self.base}/connected", address or "", qos=1, retain=True
        )

    def publish_scan_state(self, state: str) -> None:
        # state in {"idle","wifi","bt"}
        self._client.publish(f"{self.base}/scan", state, qos=1, retain=True)

    def publish_telemetry(self, tel: Telemetry) -> None:
        self._client.publish(
            f"{self.base}/telemetry", json.dumps(tel.raw), qos=0, retain=True
        )

    def publish_command_result(self, result: dict) -> None:
        self._client.publish(
            f"{self.cmd_topic}/result", json.dumps(result), qos=1
        )

    def _publish_discovery(self) -> None:
        """Announce entities to Home Assistant via MQTT discovery."""
        node_slug = slugify(self.cfg.node.node_id)
        device = {
            "identifiers": [f"biscuit_{node_slug}"],
            "name": self.cfg.node.name,
            "manufacturer": "BiscuitProject (bridge add-on)",
            "model": "Biscuit recon node (UART->MQTT bridge)",
        }
        dp = self.cfg.node.discovery_prefix

        # Availability sensor: last BT observation as JSON attributes.
        self._client.publish(
            f"{dp}/sensor/biscuit_{node_slug}/bt/config",
            json.dumps(
                {
                    "name": "Last BT observation",
                    "unique_id": f"biscuit_{node_slug}_bt",
                    "state_topic": f"{self.base}/observation/bt",
                    "value_template": "{{ value_json.id }}",
                    "json_attributes_topic": f"{self.base}/observation/bt",
                    "availability_topic": self.status_topic,
                    "device": device,
                }
            ),
            qos=1,
            retain=True,
        )

        # Last Wi-Fi AP observation.
        self._client.publish(
            f"{dp}/sensor/biscuit_{node_slug}/ap/config",
            json.dumps(
                {
                    "name": "Last Wi-Fi AP",
                    "unique_id": f"biscuit_{node_slug}_ap",
                    "state_topic": f"{self.base}/observation/ap",
                    "value_template": "{{ value_json.ssid | default('(hidden)') }}",
                    "json_attributes_topic": f"{self.base}/observation/ap",
                    "availability_topic": self.status_topic,
                    "device": device,
                }
            ),
            qos=1,
            retain=True,
        )

        # Currently connected Biscuit device (BLE address or empty).
        self._client.publish(
            f"{dp}/sensor/biscuit_{node_slug}/connected/config",
            json.dumps(
                {
                    "name": "Connected Biscuit",
                    "unique_id": f"biscuit_{node_slug}_connected",
                    "state_topic": f"{self.base}/connected",
                    "availability_topic": self.status_topic,
                    "device": device,
                }
            ),
            qos=1,
            retain=True,
        )

        # Scan state (idle / wifi / bt).
        self._client.publish(
            f"{dp}/sensor/biscuit_{node_slug}/scan/config",
            json.dumps(
                {
                    "name": "Scan state",
                    "unique_id": f"biscuit_{node_slug}_scan",
                    "state_topic": f"{self.base}/scan",
                    "availability_topic": self.status_topic,
                    "device": device,
                }
            ),
            qos=1,
            retain=True,
        )

        # Connectivity binary_sensor driven by the LWT status topic.
        self._client.publish(
            f"{dp}/binary_sensor/biscuit_{node_slug}/link/config",
            json.dumps(
                {
                    "name": "Node link",
                    "unique_id": f"biscuit_{node_slug}_link",
                    "state_topic": self.status_topic,
                    "payload_on": "online",
                    "payload_off": "offline",
                    "device_class": "connectivity",
                    "device": device,
                }
            ),
            qos=1,
            retain=True,
        )
