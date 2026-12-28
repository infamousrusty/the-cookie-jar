"""The connection to the broker. Its library works in a thread of its own."""

from __future__ import annotations

import logging
import secrets
import ssl
import threading
from typing import Any, Final

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion, MQTTErrorCode
from paho.mqtt.reasoncodes import ReasonCode

from ..contracts import encode
from ..interface.facts import OFFLINE, ONLINE, STATUS_TOPIC, Fact, PlatformIs
from .settings import Settings

log = logging.getLogger(__name__)

#: What happens arrives for certain, and may arrive twice. Status and state do not wait behind
#: it: after a long break there would be no room for them. If one is lost with its connection,
#: the next one brings it.
_QOS: Final = 1
#: Messages that wait while there is no connection. What comes after them is lost.
_WAITING: Final = 1000
_SLOWEST_RETRY_S: Final = 30
_KEEPALIVE_S: Final = 30
_CONNECT_S: Final = 5.0
_LAST_WORDS_S: Final = 2.0


class _Client(mqtt.Client):
    """The library tells nobody why there is no connection, or that its thread has ended.
    This one does."""

    problem = ""

    def __init__(self, name: str) -> None:
        super().__init__(CallbackAPIVersion.VERSION2, client_id=name)
        self.over = threading.Event()

    def loop_forever(
        self, timeout: float = 1.0, retry_first_connection: bool = False
    ) -> MQTTErrorCode:
        """What the thread of the library runs."""
        try:
            return super().loop_forever(timeout, retry_first_connection)
        finally:
            self.over.set()

    def reconnect(self) -> MQTTErrorCode:
        try:
            return super().reconnect()
        except OSError as exc:
            self.problem = _in_words(exc)
            raise


class Broker:
    """:meth:`run` belongs to a thread. The rest may be called from another one.

    The library knows of its own thread only if it has started it. If not, it writes to the
    connection from whichever thread has something to say, and two messages can mix. So it is
    ``loop_start`` here, and not ``loop_forever``.
    """

    def __init__(self, settings: Settings) -> None:
        self._prefix = settings.prefix
        self._lock = threading.Lock()
        self._state: PlatformIs | None = None
        self._is_there = False
        self._said = ""
        self._lost = 0
        self._stopping = False
        # Two platforms with the same name would throw each other out again and again.
        name = f"cookie-jar-sdr-{secrets.token_hex(4)}"
        client = _Client(name)
        client.max_queued_messages_set(_WAITING)
        client.reconnect_delay_set(1, _SLOWEST_RETRY_S)
        client.connect_timeout = _CONNECT_S
        if settings.trust is not None:
            client.tls_set_context(settings.trust)
        elif settings.user is not None:
            log.warning("the password goes to the broker without encryption (SDR_MQTT_TLS=off)")
        if settings.user is not None:
            client.username_pw_set(settings.user, settings.password)
        client.will_set(self._topic(STATUS_TOPIC), OFFLINE, qos=_QOS, retain=True)
        client.on_connect = self._connected
        client.on_connect_fail = self._failed
        client.on_disconnect = self._disconnected
        client.connect_async(settings.host, settings.port, keepalive=_KEEPALIVE_S)
        self._client = client

    def _topic(self, name: str) -> str:
        return f"{self._prefix}/{name}"

    def run(self) -> None:
        """Connect, and connect again whenever that ends, until :meth:`stop`."""
        self._client.loop_start()
        self._client.over.wait()

    def stop(self) -> None:
        """Say that the platform is gone, and go."""
        self._stopping = True
        try:
            if self._client.is_connected():
                done = self._client.publish(self._topic(STATUS_TOPIC), OFFLINE, retain=True)
                done.wait_for_publish(_LAST_WORDS_S)
        except (RuntimeError, ValueError):
            log.info("the connection to the broker has ended before the last word")
        finally:
            self._client.disconnect()

    def platform_is(self, *, there: bool) -> None:
        """Whether the controller is connected. Without it nothing here is up to date."""
        with self._lock:
            self._is_there = there
            if not there:
                self._state = None
            self._tell_status()

    def publish(self, fact: Fact) -> None:
        """Send this now. Without a connection it waits, but for the state: of that only the
        newest counts, and it goes out as soon as there is one."""
        if isinstance(fact, PlatformIs):
            with self._lock:
                self._state = fact
                self._tell_state()
            return
        done = self._client.publish(self._topic(_name(fact)), encode(fact), _QOS)
        if done.rc is MQTTErrorCode.MQTT_ERR_QUEUE_SIZE:
            if not self._lost:
                log.warning("messages are lost until the broker is there again")
            self._lost += 1

    def _tell_status(self) -> None:
        if self._client.is_connected():
            word = ONLINE if self._is_there else OFFLINE
            self._client.publish(self._topic(STATUS_TOPIC), word, retain=True)

    def _tell_state(self) -> None:
        if self._client.is_connected() and self._state is not None:
            topic = self._topic(_name(self._state))
            self._client.publish(topic, encode(self._state), retain=True)

    # --- called by the library, in its thread ---

    def _connected(self, client: mqtt.Client, _: Any, __: Any, code: ReasonCode, ___: Any) -> None:
        if self._stopping:
            # It was told to go while it was connecting, and that was forgotten over it.
            client.disconnect()
            return
        if code.is_failure:
            self._say(f"it refuses: {code}")
            return
        self._said = ""
        log.info("connected to the broker")
        if self._lost:
            log.warning("%d message(s) were lost while the broker was away", self._lost)
            self._lost = 0
        with self._lock:
            self._tell_status()
            self._tell_state()

    def _failed(self, client: mqtt.Client, _: Any) -> None:
        if self._stopping:
            client.disconnect()
            return
        self._say(client.problem if isinstance(client, _Client) else "")

    def _disconnected(self, _: mqtt.Client, __: Any, ___: Any, code: ReasonCode, ____: Any) -> None:
        if code.is_failure and not self._said:
            log.warning("the connection to the broker has ended; tried again")

    def _say(self, why: str) -> None:
        """Once for each reason, or the log would hold nothing else."""
        if why != self._said:
            self._said = why
            log.warning("no connection to the broker: %s", why)


def _name(fact: Fact) -> str:
    """The last word of the topic."""
    return str(type(fact).__struct_config__.tag)


def _in_words(exc: OSError) -> str:
    """Why there is no connection, without the address."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"its certificate is refused ({exc.verify_message})"
    if isinstance(exc, ssl.SSLError):
        return "it does not speak TLS as expected"
    if isinstance(exc, TimeoutError):
        return "it does not answer"
    return exc.strerror or type(exc).__name__
