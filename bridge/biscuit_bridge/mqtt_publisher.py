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

Which broker is used, and over what transport, is decided in ``preflight.py``
and nowhere else: verified TLS to the operator's broker, or the broker the
Home Assistant Supervisor announces, inside the host. Broker settings that
cannot be used do not stop the bridge: they stop the connection, and are kept
as set-up findings for the log and the interface.

The broker does not have to be there. The connection is made in the
background and retried with back-off, at start as well as after a loss, so the
bridge (BLE control, the web UI) keeps running and joins the broker when it
appears. While there is no connection nothing is queued: state that matters is
retained on the broker and published again in full on every connect.

The command topic is an untrusted input: whoever may publish there chooses the
bytes. ``read_command`` decides what is a command, before anything else sees
the message.
"""

from __future__ import annotations

import json
import logging
import math
import re
import socket
import ssl
import threading
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any, NoReturn

import paho.mqtt.client as mqtt

from . import __version__, receiver_entities, receiver_senders, supervisor
from .access import IpNetwork
from .commands import CommandError
from .config import BridgeConfig
from .link import LinkState
from .parser import Telemetry
from .preflight import (
    BrokerNotUsable,
    Finding,
    Target,
    announced_target,
    resolve_within,
    static_target,
)
from .sighting import ACCESS_POINT, BLUETOOTH, Sighting, telemetry

log = logging.getLogger("biscuit_bridge.mqtt")

_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_NOT_IN_ENTITY_ID = re.compile(r"[^a-z0-9]+")
# Who announces an entity: Home Assistant names it in its log and diagnostics.
_ORIGIN = {
    "name": "The Cookie Jar",
    "sw_version": __version__,
    "support_url": "https://github.com/infamousrusty/the-cookie-jar",
}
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

# Longest message taken as a command, in bytes. The longest frame a Biscuit is
# sent is 2,048 characters (catalogue.MAX_COMMAND_LEN); this is that frame with
# as much again for the JSON around it and for escaped characters.
MAX_COMMAND_BYTES = 4096
# Deepest nesting taken in a command. A command is a flat object, so this is
# room to spare. It is checked before the message is decoded, so that the
# decoder only ever sees shallow text.
MAX_COMMAND_DEPTH = 8

# Why a message on the command topic was refused: the ``error`` of its answer.
RETAINED = "retained_not_accepted"
TOO_LONG = "command_too_long"
NOT_JSON = "invalid_json"
NOT_AN_OBJECT = "payload_not_object"
_REFUSED_BECAUSE = {
    RETAINED: (
        "it is a retained message, which the broker would deliver again at every "
        "connection; publish commands without the retain flag, and remove this one "
        "by publishing an empty retained message to the same topic"
    ),
    TOO_LONG: f"it is longer than {MAX_COMMAND_BYTES} bytes",
    NOT_JSON: "it is not JSON text a command could be",
    NOT_AN_OBJECT: "it is JSON, but not an object",
}


def _nests_deeper(text: str, limit: int) -> bool:
    """Whether brackets outside strings nest deeper than ``limit``."""
    depth = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > limit:
                return True
        elif char in "]}":
            depth -= 1
    return False


def _finite(number: str) -> float:
    value = float(number)
    if not math.isfinite(value):
        raise ValueError("out of range")
    return value


def _not_json(constant: str) -> NoReturn:
    """NaN and Infinity: Python's decoder takes them, JSON does not have them."""
    raise ValueError(constant)


def read_command(message: bytes | bytearray) -> dict[str, Any]:
    """The command in a message from the broker: a small JSON object.

    Raises ``CommandError`` with a short code for anything else, and nothing
    but that, whatever the bytes are. What the object asks for is not judged
    here; that is ``commands.plan()``.
    """
    if len(message) > MAX_COMMAND_BYTES:
        raise CommandError(TOO_LONG)
    try:
        text = message.decode("utf-8")
        if _nests_deeper(text, MAX_COMMAND_DEPTH):
            raise CommandError(NOT_JSON)
        command = json.loads(text, parse_float=_finite, parse_constant=_not_json)
    except CommandError:
        raise
    except ValueError:  # not UTF-8, not JSON, or a number no float can hold
        raise CommandError(NOT_JSON) from None
    if not isinstance(command, dict):
        raise CommandError(NOT_AN_OBJECT)
    return command


def slugify(value: str) -> str:
    """Make an attacker-controlled string safe for use in a topic/id segment."""
    value = _SLUG_RE.sub("_", value.strip())
    return value[:64] or "unknown"


def default_entity_id(component: str, unique_id: str) -> str:
    """The entity id that an entity starts with in Home Assistant.

    Left to itself Home Assistant makes one from the names of the device and the
    entity. The node's name is the operator's to choose, so no example could say
    what the id is. An entity that Home Assistant already has keeps the id it has;
    one that was withdrawn in between comes back with this one.
    """
    return f"{component}.{_NOT_IN_ENTITY_ID.sub('_', unique_id.lower())}"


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
    # Called on the network thread before every attempt. It may change where
    # the attempt goes, or raise OSError to abandon it (retried like any
    # other failed attempt).
    before_attempt: Callable[[], None] | None = None
    # When not empty, every address the broker's name resolves to must be
    # inside one of these, and the connection is made to an address that was
    # checked, not to the name a second time.
    networks: tuple[IpNetwork, ...] = ()

    def reconnect(self) -> mqtt.MQTTErrorCode:
        try:
            if self.before_attempt is not None:
                self._prepare()
            return super().reconnect()
        except OSError as err:
            self.last_connect_error = describe_connect_error(err)
            raise

    def _handle_connack(self) -> mqtt.MQTTErrorCode:
        # A broker that does not take MQTT 3.1.1 has refused the connection, and
        # that is reported and tried again later like every other refusal. paho
        # would connect again with 3.1 instead, from inside this handler, where
        # an attempt that fails ends the network thread. It has nothing older
        # to turn to for a client that speaks 3.1 already.
        self._protocol = mqtt.MQTTv31
        try:
            return super()._handle_connack()
        finally:
            self._protocol = mqtt.MQTTv311

    def _prepare(self) -> None:
        try:
            self.before_attempt()  # type: ignore[misc]  # checked by the caller
        except OSError:
            raise
        except Exception as err:
            # Anything else would end paho's network thread without a word,
            # and with it every later attempt. Reported as a failed attempt
            # instead; the type only, since the cause is a defect, not input.
            log.exception("could not prepare the connection attempt")
            raise OSError(
                f"could not prepare the connection attempt ({type(err).__name__})"
            ) from err

    def aim(self, host: str, port: int) -> None:
        """Set where the next attempt goes. Only with no connection open.

        paho's own ``host`` and ``port`` setters refuse between
        ``connect_async()`` and the first connection, which is exactly when
        the announced broker becomes known.
        """
        self._host = host
        self._port = port

    def _create_socket_connection(self) -> socket.socket:
        # paho resolves the name inside socket.create_connection(), so the
        # only way to connect to the address that was checked is to open the
        # socket here. The host name is kept for TLS, which verifies it.
        if not self.networks:
            return super()._create_socket_connection()
        *others, last = resolve_within(self._host, self._port, self.networks)
        for address in others:
            try:
                return socket.create_connection(
                    (address, self._port), timeout=self._connect_timeout
                )
            except OSError:
                continue
        return socket.create_connection((last, self._port), timeout=self._connect_timeout)


class _SetUpNeeded(OSError):
    """An attempt abandoned because of a set-up finding (kept by the publisher)."""


# Where paho is pointed until the announced broker has been read. The name is
# reserved (RFC 6761) and never resolves, so if the read were ever skipped
# nothing would connect anywhere.
_NOT_YET_KNOWN = "announced-broker.invalid"


def _no_supervisor() -> supervisor.MqttService:
    raise supervisor.ServiceUnavailable(supervisor.NO_SUPERVISOR)


class MqttPublisher:
    def __init__(
        self,
        cfg: BridgeConfig,
        *,
        service: Callable[[], supervisor.MqttService] = _no_supervisor,
    ):
        self.cfg = cfg
        self.base = f"{cfg.node.base_topic}/{slugify(cfg.node.node_id)}"
        self.status_topic = f"{self.base}/status"
        self.cmd_topic = f"{self.base}/cmd"
        self.connection_topic = f"{self.base}/connection"
        self._client = _Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"biscuit-bridge-{slugify(cfg.node.node_id)}",
            # Not MQTT 5. The bridge uses nothing it adds, and to a client of
            # 3.1.1 the broker does not pass on the properties that whoever
            # published a message had put beside it. The client library would
            # read those by itself, before any check here.
            protocol=mqtt.MQTTv311,
        )
        self._client.will_set(self.status_topic, "offline", qos=1, retain=True)
        self._client.reconnect_delay_set(RECONNECT_MIN_DELAY, RECONNECT_MAX_DELAY)
        self._client.max_queued_messages_set(MAX_QUEUED_MESSAGES)
        self._client.connect_timeout = CONNECT_TIMEOUT
        # What stops the broker connection, if anything. With a finding here
        # no socket is opened and no credential is sent.
        self.findings: tuple[Finding, ...] = ()
        # The broker in use: fixed by the settings, or (homeassistant profile)
        # read from the Supervisor before every attempt.
        self._target: Target | None = None
        self._service = service
        self._announced = False
        # True when the settings themselves cannot be used: nothing is started.
        self._blocked = False
        try:
            target = static_target(cfg)
        except BrokerNotUsable as err:
            self.findings = (err.finding,)
            self._blocked = True
        else:
            if target is None:
                self._announced = True
                self._client.before_attempt = self._read_announcement
            else:
                self._use(target)
        self._started = False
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
        # Messages on the command topic that were not taken as commands, by
        # reason. Written on paho's network thread.
        self.refused_commands: Counter[str] = Counter()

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

        With settings that cannot be used nothing is attempted. The finding
        is logged once, here, with the action that resolves it.
        """
        if self._blocked:
            for finding in self.findings:
                log.error("set-up needed %s", finding.line())
            log.error(
                "not connecting to the MQTT broker until that is resolved; the "
                "rest of the bridge is running"
            )
            return
        self._started = True
        self._client.on_connect = self._handle_connect
        self._client.on_connect_fail = self._handle_connect_fail
        self._client.on_disconnect = self._handle_disconnect
        self._client.on_message = self._handle_message
        self._client.on_log = self._handle_log
        if self._target is None:
            log.info("connecting to the MQTT broker the Home Assistant Supervisor announces")
            self._client.connect_async(_NOT_YET_KNOWN, 1883, keepalive=30)
        else:
            for note in self._target.notes:
                log.warning("%s", note)
            log.info("connecting to the MQTT broker at %s", self._endpoint())
            self._client.connect_async(self._target.host, self._target.port, keepalive=30)
        self._client.loop_start()

    # -- which broker --------------------------------------------------------

    def _use(self, target: Target) -> None:
        """Point the client at ``target``. Only ever with no connection open."""
        previous = self._target
        if previous is None:
            if target.tls is not None:
                self._client.tls_set_context(target.tls)
        elif (previous.tls is None) != (target.tls is None):
            # paho fixes TLS for the life of the client. This does not happen
            # with the stock broker, which always announces plain MQTT.
            raise OSError(
                "the announced broker changed between plain MQTT and TLS; "
                "restart the app to follow it"
            )
        self._client.username_pw_set(target.username, target.password)
        self._client.networks = target.networks
        self._target = target

    def _read_announcement(self) -> None:
        """Before each attempt (paho's thread): read the announced broker again.

        The entry is removed while the broker app is stopped and written
        again when it starts, so it is never cached. A finding abandons the
        attempt; paho retries with back-off, which is what re-checks it.
        """
        try:
            target = announced_target(self.cfg, self._service)
        except BrokerNotUsable as err:
            self.findings = (err.finding,)
            raise _SetUpNeeded(err.finding.line()) from err
        self.findings = ()
        previous = self._target
        self._use(target)
        self._client.aim(target.host, target.port)
        if previous is None or previous.notes != target.notes:
            for note in target.notes:
                log.warning("%s", note)

    def _endpoint(self) -> str:
        if self._target is None:
            return "the address the Home Assistant Supervisor announces"
        return f"{self._target.host}:{self._target.port}"

    @property
    def profile(self) -> str:
        """The connection profile in force (``tls``, ``homeassistant``, ...)."""
        if self._target is not None:
            return self._target.profile
        return self.cfg.mqtt.connection

    @property
    def tier(self) -> str:
        """How the connection is protected, or "" while that is not known."""
        return self._target.tier if self._target is not None else ""

    @property
    def shared_account(self) -> bool:
        """True when the broker account is one every app on the host can get."""
        return self._target is not None and self._target.shared_account

    def disconnect(self) -> None:
        self._closing = True
        if not self._started:
            return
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
            "cannot connect to the MQTT broker at %s (%s); attempt %d, "
            "retrying with back-off up to %d s",
            self._endpoint(),
            reason,
            self._failures,
            RECONNECT_MAX_DELAY,
        )

    def _note_set_up(self, finding: Finding) -> None:
        """Log a finding met on an attempt: once as an error, then quietly."""
        self._failures += 1
        line = finding.line()
        changed = line != self._last_failure
        self._last_failure = line
        if changed:
            log.error(
                "set-up needed %s; not connecting, and checking again with back-off up to %d s",
                line,
                RECONNECT_MAX_DELAY,
            )
        else:
            log.debug("set-up still needed [%s]; attempt %d", finding.code, self._failures)

    def _handle_connect_fail(self, client, userdata):
        if self.findings:
            self._note_set_up(self.findings[0])
        else:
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
        # How this connection is protected, for whoever looks at the node in
        # Home Assistant: tls-mutual, tls, local or plain.
        client.publish(self.connection_topic, self.tier, qos=1, retain=True)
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
        try:
            self._take_command(msg)
        except Exception:
            # Nothing may leave this callback: paho ends its network thread on
            # an exception, and with it the connection and every retry.
            log.exception("a message on the command topic could not be handled")

    def _take_command(self, msg: mqtt.MQTTMessage) -> None:
        """Hand a command over, or refuse the message and say why."""
        if not msg.payload:
            # How a retained message is removed from a topic. Not a command.
            return
        try:
            # The flag is set only on what the broker had kept from before this
            # subscription. It would come back at every connection, so it is
            # not something asked for now, and it is not even read.
            if msg.retain:
                raise CommandError(RETAINED)
            command = read_command(msg.payload)
        except CommandError as refusal:
            self._refuse_command(str(refusal))
            return
        if self._on_command is not None:
            self._on_command(command)

    def _refuse_command(self, reason: str) -> None:
        """Count, log and answer a message that is not a command.

        The log says why, never what was in it, and thins out as the count
        grows (1st, 2nd, 4th, 8th ...), so that a client that keeps sending
        cannot fill it.
        """
        self.refused_commands[reason] += 1
        count = self.refused_commands[reason]
        log.log(
            logging.WARNING if count & (count - 1) == 0 else logging.DEBUG,
            "refused a message on the command topic: %s (%s, %d since the start)",
            _REFUSED_BECAUSE[reason],
            reason,
            count,
        )
        self.publish_command_result({"ok": False, "command": None, "error": reason})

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

    def publish_sighting(self, seen: Sighting) -> None:
        """One observation, on the topic of its kind."""
        payload = json.dumps({**seen.published(), "ts": seen.at})
        self._publish(f"{self.base}/observation/{seen.kind}", payload, qos=0)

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

    def publish_link(self, state: str) -> None:
        # state is a link.LinkState
        self._publish(f"{self.base}/link", state, qos=1, retain=True)

    def publish_scan_state(self, state: str) -> None:
        # state in {"idle","wifi","bt"}
        self._publish(f"{self.base}/scan", state, qos=1, retain=True)

    def publish_telemetry(self, tel: Telemetry) -> None:
        if known := telemetry(tel):
            self._publish(f"{self.base}/telemetry", json.dumps(known), qos=0, retain=True)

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

    def publish_receiver_events_entity(self, enabled: bool) -> None:
        """Offer the first-seen ``event`` entity, or withdraw it (empty, retained)."""
        topic = receiver_entities.event_config_topic(
            self.cfg.node.discovery_prefix, slugify(self.cfg.node.node_id)
        )
        if not enabled:
            self._publish(topic, "", qos=1, retain=True)
            return
        config = receiver_entities.event_discovery(
            base=self.base,
            node_slug=slugify(self.cfg.node.node_id),
            node_name=self.cfg.node.name,
            bridge_status_topic=self.status_topic,
        )
        self._announce(topic, config)

    def publish_receiver_event(self, event: Mapping[str, Any]) -> bool:
        """One first-seen event. Not retained: it happened once."""
        return self._publish(receiver_entities.event_topic(self.base), json.dumps(event), qos=1)

    def publish_sender(self, sender_id: str, name: str | None) -> bool:
        """Announce a sender of the receiver as a device, or take it back without a name."""
        node_slug = slugify(self.cfg.node.node_id)
        topic = receiver_senders.config_topic(self.cfg.node.discovery_prefix, node_slug, sender_id)
        if name is None:
            state = receiver_senders.state_topic(self.base, sender_id)
            return self._publish(state, "", qos=1, retain=True) and self._publish(
                topic, "", qos=1, retain=True
            )
        config = receiver_senders.discovery(
            sender_id,
            name,
            base=self.base,
            node_slug=node_slug,
            availability=receiver_entities.both(self.base, self.status_topic),
        )
        payload = json.dumps({**config, "origin": _ORIGIN})
        return self._publish(topic, payload, qos=1, retain=True)

    def publish_sender_state(self, sender_id: str, state: Mapping[str, Any]) -> bool:
        topic = receiver_senders.state_topic(self.base, sender_id)
        return self._publish(topic, json.dumps(state), qos=1, retain=True)

    def publish_findings_entity(self, enabled: bool) -> bool:
        """Offer the ``event`` entity of new findings, or withdraw it."""
        node_slug = slugify(self.cfg.node.node_id)
        topic = receiver_senders.event_config_topic(self.cfg.node.discovery_prefix, node_slug)
        if not enabled:
            return self._publish(topic, "", qos=1, retain=True)
        return self._announce(
            topic,
            receiver_senders.event_discovery(
                base=self.base,
                node_slug=node_slug,
                availability=receiver_entities.both(self.base, self.status_topic),
                device=receiver_entities.device(node_slug, self.cfg.node.name),
            ),
        )

    def publish_finding(self, event: Mapping[str, Any]) -> bool:
        """One new finding. Not retained: it happened once."""
        return self._publish(receiver_senders.event_topic(self.base), json.dumps(event), qos=1)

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
                receiver_entities.event_config_topic(dp, node_slug),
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
            self._announce(topic, config)

    def _announce(self, topic: str, config: Mapping[str, Any]) -> bool:
        """One entity's discovery message: its id, and which program and version sent it."""
        component = topic.removeprefix(f"{self.cfg.node.discovery_prefix}/").split("/")[0]
        payload = {
            **config,
            "default_entity_id": default_entity_id(component, config["unique_id"]),
            "origin": _ORIGIN,
        }
        return self._publish(topic, json.dumps(payload), qos=1, retain=True)

    def _publish_discovery(self) -> None:
        """Announce entities to Home Assistant via MQTT discovery."""
        node_slug = slugify(self.cfg.node.node_id)
        device = {
            "identifiers": [f"biscuit_{node_slug}"],
            "name": self.cfg.node.name,
            "manufacturer": "The Cookie Jar",
            "model": "The Cookie Jar node (BLE/UART to MQTT bridge)",
            "sw_version": __version__,
        }
        dp = self.cfg.node.discovery_prefix

        # When something was last heard, and nothing about it. Home Assistant's
        # recorder keeps every state and every attribute of an entity, and over
        # MQTT an attribute cannot be marked as not for keeping. What was heard is
        # on the topic itself and in the app's live results.
        for kind, key, name in (
            (BLUETOOTH, "last_bt_observation", "Last BT observation"),
            (ACCESS_POINT, "last_wi_fi_ap", "Last Wi-Fi AP"),
        ):
            # Up to 1.0.0-alpha.9 an entity of the same name showed what was heard.
            # It goes, rather than change: while Home Assistant runs, an entity
            # keeps the attributes it had, whatever is announced for it later.
            self._publish(f"{dp}/sensor/biscuit_{node_slug}/{kind}/config", "", qos=1, retain=True)
            self._announce(
                f"{dp}/sensor/biscuit_{node_slug}/{key}/config",
                {
                    "name": name,
                    "unique_id": f"biscuit_{node_slug}_{key}",
                    "state_topic": f"{self.base}/observation/{kind}",
                    "value_template": "{{ value_json.ts }}",
                    "device_class": "timestamp",
                    "enabled_by_default": False,
                    "availability_topic": self.status_topic,
                    "device": device,
                },
            )

        # How the broker connection is protected (tls-mutual / tls / local / plain).
        self._announce(
            f"{dp}/sensor/biscuit_{node_slug}/broker_connection/config",
            {
                "name": "Broker connection",
                "unique_id": f"biscuit_{node_slug}_broker_connection",
                "state_topic": self.connection_topic,
                "availability_topic": self.status_topic,
                "entity_category": "diagnostic",
                "icon": "mdi:lan-connect",
                "device": device,
            },
        )

        # Currently connected Biscuit device (BLE address or empty).
        self._announce(
            f"{dp}/sensor/biscuit_{node_slug}/connected/config",
            {
                "name": "Connected Biscuit",
                "unique_id": f"biscuit_{node_slug}_connected",
                "state_topic": f"{self.base}/connected",
                "availability_topic": self.status_topic,
                "device": device,
            },
        )

        # What the link to it is doing, so that an automation can tell a Biscuit
        # that was lost from one that nobody wants.
        self._announce(
            f"{dp}/sensor/biscuit_{node_slug}/biscuit_link/config",
            {
                "name": "Biscuit link",
                "unique_id": f"biscuit_{node_slug}_biscuit_link",
                "state_topic": f"{self.base}/link",
                "availability_topic": self.status_topic,
                "device_class": "enum",
                "options": [state.value for state in LinkState],
                "device": device,
            },
        )

        # Scan state (idle / wifi / bt).
        self._announce(
            f"{dp}/sensor/biscuit_{node_slug}/scan/config",
            {
                "name": "Scan state",
                "unique_id": f"biscuit_{node_slug}_scan",
                "state_topic": f"{self.base}/scan",
                "availability_topic": self.status_topic,
                "device": device,
            },
        )

        # Connectivity binary_sensor driven by the LWT status topic.
        self._announce(
            f"{dp}/binary_sensor/biscuit_{node_slug}/link/config",
            {
                "name": "Node link",
                "unique_id": f"biscuit_{node_slug}_link",
                "state_topic": self.status_topic,
                "payload_on": "online",
                "payload_off": "offline",
                "device_class": "connectivity",
                "device": device,
            },
        )

        # The upload receiver's entities, or their removal if it is off.
        self._publish_receiver_discovery()
