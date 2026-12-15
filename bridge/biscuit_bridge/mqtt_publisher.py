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

The broker does not have to be there. The connection is made in the
background and retried with back-off, at start as well as after a loss, so the
bridge (BLE control, the web UI) keeps running and joins the broker when it
appears. While there is no connection nothing is queued: state that matters is
retained on the broker and published again in full on every connect.
"""

from __future__ import annotations

import json
import logging
import os
import re
import ssl
import threading
from collections.abc import Callable, Mapping

import paho.mqtt.client as mqtt

from . import receiver_entities
from .config import BridgeConfig, ConfigError
from .parser import APObservation, BTObservation, STAObservation, Telemetry

log = logging.getLogger("biscuit_bridge.mqtt")

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
# How paho words a socket error in its own log; dropped, the cause stands alone.
_PAHO_SOCKET_PREFIX = re.compile(r"^failed to (?:receive|send) on socket: ")

# Seconds between connection attempts: doubled after each failure, from the
# first value up to the second, and reset once the broker accepts the session.
RECONNECT_MIN_DELAY = 1
RECONNECT_MAX_DELAY = 60
# Seconds one attempt may take to open the socket.
CONNECT_TIMEOUT = 10.0
# Backstop on paho's own queue of unacknowledged QoS 1 messages. Publishing is
# refused while there is no connection, so this only bounds what can pile up
# between a connection dying and that being noticed.
MAX_QUEUED_MESSAGES = 256
# Seconds shutdown waits for the "offline" status to reach the broker.
OFFLINE_PUBLISH_TIMEOUT = 2.0
# Longest socket error text carried into a log line.
SOCKET_ERROR_MAX_LENGTH = 200


def slugify(value: str) -> str:
    """Make an attacker-controlled string safe for use in a topic/id segment."""
    value = _SLUG_RE.sub("_", value.strip())
    return value[:64] or "unknown"


def describe_connect_error(error: OSError) -> str:
    """One line saying why a connection attempt failed, for the log.

    Only the error's class and the operating system's or TLS library's own
    text: no address beyond what the configuration already holds, and never a
    credential (none is involved before the broker answers).
    """
    if isinstance(error, ssl.SSLCertVerificationError):
        detail = error.verify_message or "certificate verification failed"
    elif isinstance(error, TimeoutError):
        detail = "timed out"
    else:
        detail = error.strerror or str(error) or "no detail"
    return f"{type(error).__name__}: {detail}"


class _Client(mqtt.Client):
    """paho's client, remembering why its last connection attempt failed.

    paho retries a failed attempt by itself and reports only that it failed
    (``on_connect_fail`` carries no reason). The reason is what an operator
    needs: a refused port, a name that does not resolve and a certificate that
    does not verify are three different faults.
    """

    last_connect_error = ""

    def reconnect(self) -> mqtt.MQTTErrorCode:
        try:
            return super().reconnect()
        except OSError as err:
            self.last_connect_error = describe_connect_error(err)
            raise


def _require_file(option: str, path: str | None) -> None:
    """Refuse, naming the option and the path, a file that cannot be read."""
    if not path or not os.path.exists(path):
        raise ConfigError(f"{option} is {path}, which does not exist")
    if not os.path.isfile(path):
        raise ConfigError(f"{option} is {path}, which is not a file")
    if not os.access(path, os.R_OK):
        raise ConfigError(f"{option} is {path}, which this process cannot read")


def _no_passphrase() -> str:
    raise ValueError("the key is encrypted; a passphrase cannot be supplied")


def _tls_reason(err: BaseException) -> str:
    """The useful part of a TLS library error, on one line."""
    text = " ".join(str(getattr(err, "strerror", None) or err).split())
    return text or type(err).__name__


class MqttPublisher:
    def __init__(self, cfg: BridgeConfig):
        self.cfg = cfg
        self.base = f"{cfg.node.base_topic}/{slugify(cfg.node.node_id)}"
        self.status_topic = f"{self.base}/status"
        self.cmd_topic = f"{self.base}/cmd"
        self._client = _Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"biscuit-bridge-{slugify(cfg.node.node_id)}",
            protocol=mqtt.MQTTv5,
        )
        self._client.username_pw_set(cfg.mqtt.username, cfg.mqtt.password)
        self._client.will_set(self.status_topic, "offline", qos=1, retain=True)
        self._client.reconnect_delay_set(RECONNECT_MIN_DELAY, RECONNECT_MAX_DELAY)
        self._client.max_queued_messages_set(MAX_QUEUED_MESSAGES)
        self._client.connect_timeout = CONNECT_TIMEOUT
        if cfg.mqtt.tls:
            self._configure_tls()
        self._on_command = None  # set by run loop
        self._on_connected: Callable[[], None] | None = None
        self._connected = threading.Event()
        self._closing = False
        # Written only on paho's network thread.
        self._failures = 0
        self._last_failure = ""
        # Whether the broker answered the current attempt with a refusal, and
        # the last error paho met on the socket: together they tell a
        # connection that ended before any answer from one already reported.
        self._refused = False
        self._socket_error = ""

    def _configure_tls(self) -> None:
        m = self.cfg.mqtt
        # The TLS library reports a missing file without naming it, and a file
        # that is not a certificate with an OpenSSL error code. Both are the
        # operator's to fix, so both are said in their terms.
        _require_file("mqtt.ca_cert", m.ca_cert)
        try:
            ctx = ssl.create_default_context(cafile=m.ca_cert)
        except (OSError, ValueError) as err:  # ssl.SSLError is an OSError
            raise ConfigError(
                f"mqtt.ca_cert is {m.ca_cert}, which could not be loaded as a "
                f"PEM CA certificate ({_tls_reason(err)})"
            ) from err
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if m.client_cert and m.client_key:
            _require_file("mqtt.client_cert", m.client_cert)
            _require_file("mqtt.client_key", m.client_key)
            try:
                # A callable that fails keeps OpenSSL from asking a terminal
                # for the passphrase of an encrypted key.
                ctx.load_cert_chain(m.client_cert, m.client_key, password=_no_passphrase)
            except (OSError, ValueError) as err:
                raise ConfigError(
                    f"mqtt.client_cert ({m.client_cert}) and mqtt.client_key "
                    f"({m.client_key}) could not be loaded as a PEM certificate "
                    f"and its unencrypted key ({_tls_reason(err)})"
                ) from err
        # Hostname + chain verification stay on; config.validate() forbids
        # disabling them.
        self._client.tls_set_context(ctx)

    def set_command_handler(self, handler) -> None:
        self._on_command = handler

    def set_connected_handler(self, handler: Callable[[], None]) -> None:
        """Call ``handler`` (on paho's thread) each time the broker accepts us.

        Nothing published while there was no connection was kept, so this is
        where the owner of the retained state publishes it again.
        """
        self._on_connected = handler

    @property
    def is_connected(self) -> bool:
        """True while the broker has accepted the session and it is up."""
        return self._connected.is_set()

    def connect(self) -> None:
        """Start connecting, in the background, and keep trying.

        Returns at once and never raises for an unreachable broker: the first
        attempt is made on paho's network thread like every later one.
        """
        self._client.on_connect = self._handle_connect
        self._client.on_connect_fail = self._handle_connect_fail
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message
        self._client.on_log = self._handle_log
        log.info("connecting to the MQTT broker at %s:%d", self.cfg.mqtt.host, self.cfg.mqtt.port)
        self._client.connect_async(self.cfg.mqtt.host, self.cfg.mqtt.port, keepalive=30)
        self._client.loop_start()

    def disconnect(self) -> None:
        self._closing = True
        try:
            if self.is_connected:
                # A clean DISCONNECT suppresses the Last Will, so "offline" has
                # to be delivered by hand, and given a moment to get there.
                info = self._client.publish(self.status_topic, "offline", qos=1, retain=True)
                try:
                    info.wait_for_publish(OFFLINE_PUBLISH_TIMEOUT)
                except (RuntimeError, ValueError):
                    log.debug("the offline status was not confirmed before shutdown")
        finally:
            self._connected.clear()
            # DISCONNECT is queued for the network thread to send, so it goes
            # before the thread is stopped. With no connection it only marks
            # the client as leaving, which ends the retry loop at once.
            self._client.disconnect()
            self._client.loop_stop()

    # -- callbacks ---------------------------------------------------------

    def _note_failure(self, reason: str) -> None:
        """Log a failed attempt: loudly when it is news, quietly when it is not."""
        self._failures += 1
        changed = reason != self._last_failure
        self._last_failure = reason
        # 1st, 2nd, 4th, 8th ... so a long outage is not one line per attempt.
        milestone = self._failures & (self._failures - 1) == 0
        log.log(
            logging.WARNING if changed or milestone else logging.DEBUG,
            "cannot connect to the MQTT broker at %s:%d (%s); attempt %d, "
            "retrying with back-off up to %d s",
            self.cfg.mqtt.host,
            self.cfg.mqtt.port,
            reason,
            self._failures,
            RECONNECT_MAX_DELAY,
        )

    def _handle_connect_fail(self, client, userdata):
        self._note_failure(client.last_connect_error or "connection failed")

    def _handle_log(self, client, userdata, level, text):
        """Keep the reason paho gives when it abandons the socket.

        A connection that dies after it was opened reaches ``on_disconnect``
        as "Unspecified error"; the cause (a TLS alert from the broker, a
        reset) is only in paho's own error line. The text comes from the
        operating system or the TLS library, never from a payload.
        """
        if level == mqtt.MQTT_LOG_ERR:
            detail = _PAHO_SOCKET_PREFIX.sub("", " ".join(text.split()))
            self._socket_error = detail[:SOCKET_ERROR_MAX_LENGTH]

    def _handle_connect(self, client, userdata, flags, reason_code, properties=None):
        self._socket_error = ""
        if reason_code.is_failure:
            # The broker answered and said no: wrong credentials, not
            # authorised, banned. paho goes on retrying with back-off.
            self._refused = True
            self._note_failure(f"refused by the broker: {reason_code}")
            return
        if self._failures:
            log.info("connected to the MQTT broker after %d failed attempt(s)", self._failures)
        else:
            log.info("connected to the MQTT broker")
        self._failures = 0
        self._last_failure = ""
        self._connected.set()
        client.publish(self.status_topic, "online", qos=1, retain=True)
        client.subscribe(self.cmd_topic, qos=1)
        self._publish_discovery()
        if self._on_connected is not None:
            self._on_connected()

    def _handle_disconnect(self, client, userdata, flags, reason_code, properties=None):
        was_connected = self._connected.is_set()
        self._connected.clear()
        refused, self._refused = self._refused, False
        socket_error, self._socket_error = self._socket_error, ""
        if self._closing:
            return
        if was_connected:
            log.warning("MQTT broker connection lost (%s); reconnecting", reason_code)
        elif not refused:
            # The socket opened, and for TLS the handshake finished as far as
            # this side could tell, then the connection ended with no answer.
            # A broker that requires a client certificate does exactly this
            # under TLS 1.3: its verdict arrives as an alert after the
            # handshake. Without this line the log would show nothing at all.
            self._note_failure(
                "the connection ended before the broker accepted the session: "
                + (socket_error or str(reason_code))
            )

    def _handle_message(self, client, userdata, msg):
        if self._on_command is None:
            return
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = {"raw": msg.payload[:128].decode("latin-1", "replace")}
        self._on_command(payload)

    # -- publishing --------------------------------------------------------

    def _publish(self, topic: str, payload: str, qos: int = 0, retain: bool = False) -> bool:
        """Publish if there is a connection. Return whether it was handed over.

        With no connection the message is dropped, not queued: observations
        are only worth having live, and retained state is published again in
        full on the next connect. Queueing instead would grow without bound for
        as long as the broker stayed away, then deliver stale state first.
        """
        if not self._connected.is_set():
            return False
        return self._client.publish(topic, payload, qos=qos, retain=retain).rc == (
            mqtt.MQTT_ERR_SUCCESS
        )

    def publish_observation(self, obs: BTObservation, display_id: str) -> None:
        topic = f"{self.base}/observation/bt"
        self._publish(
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
        self._publish(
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
        self._publish(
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
        self._publish(
            f"{self.base}/devices",
            json.dumps({"devices": devices}),
            qos=1,
            retain=True,
        )

    def publish_connected(self, address: str) -> None:
        self._publish(f"{self.base}/connected", address or "", qos=1, retain=True)

    def publish_scan_state(self, state: str) -> None:
        # state in {"idle","wifi","bt"}
        self._publish(f"{self.base}/scan", state, qos=1, retain=True)

    def publish_telemetry(self, tel: Telemetry) -> None:
        self._publish(f"{self.base}/telemetry", json.dumps(tel.raw), qos=0, retain=True)

    def publish_command_result(self, result: dict) -> None:
        self._publish(f"{self.cmd_topic}/result", json.dumps(result), qos=1)

    def publish_receiver_available(self, available: bool) -> None:
        """Retained: whether the upload receiver answered the last status poll."""
        self._publish(
            receiver_entities.status_topic(self.base),
            receiver_entities.ONLINE if available else receiver_entities.OFFLINE,
            qos=1,
            retain=True,
        )

    def publish_receiver_state(self, state: Mapping[str, int | float | None]) -> None:
        """Retained: the upload receiver's counters (numbers only)."""
        self._publish(
            receiver_entities.state_topic(self.base), json.dumps(state), qos=1, retain=True
        )

    def _publish_receiver_discovery(self) -> None:
        """Announce the receiver's entities, or withdraw them.

        With no receiver configured, an empty retained message on each topic
        removes entities (and the two state topics) left by an earlier start
        that had one; with nothing to remove it does nothing.
        """
        node_slug = slugify(self.cfg.node.node_id)
        dp = self.cfg.node.discovery_prefix
        if not self.cfg.receiver.admin_socket:
            for topic in (
                *receiver_entities.config_topics(dp, node_slug),
                receiver_entities.state_topic(self.base),
                receiver_entities.status_topic(self.base),
            ):
                self._publish(topic, "", qos=1, retain=True)
            return
        configs = receiver_entities.discovery(
            discovery_prefix=dp,
            base=self.base,
            node_slug=node_slug,
            node_name=self.cfg.node.name,
            bridge_status_topic=self.status_topic,
        )
        for topic, config in configs.items():
            self._publish(topic, json.dumps(config), qos=1, retain=True)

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
        self._publish(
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
        self._publish(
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
        self._publish(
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
        self._publish(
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
        self._publish(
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

        # The upload receiver's entities, or their removal if it is off.
        self._publish_receiver_discovery()
