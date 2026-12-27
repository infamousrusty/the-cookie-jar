"""The bridge's MQTT connection, against a real broker.

What is under test is behaviour over time: a broker that is not there when the
bridge starts, one that goes away and comes back, one that says no, one whose
certificate does not verify. None of that can be shown with a stub client, so
these tests start Mosquitto on a loopback port and watch what actually reaches
it.

They need the ``mosquitto`` binary. Without it they are skipped, unless
``BRIDGE_REQUIRE_BROKER`` is set (as it is in CI), in which case its absence is
a failure: a suite that silently skipped its integration tests would report
green for code nobody ran.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import logging
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

from biscuit_bridge import mqtt_publisher, preflight, supervisor
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.identity import MacMode, pseudonymise
from biscuit_bridge.mqtt_publisher import MqttPublisher, describe_connect_error
from biscuit_bridge.parser import parse_line
from biscuit_bridge.runner import Runner
from biscuit_bridge.sighting import Policy, sighting

MOSQUITTO = shutil.which("mosquitto") or shutil.which("mosquitto", path="/usr/sbin:/usr/local/sbin")
MOSQUITTO_PASSWD = shutil.which("mosquitto_passwd")
OPENSSL = shutil.which("openssl")
REQUIRED = bool(os.environ.get("BRIDGE_REQUIRE_BROKER"))

USER, PASSWORD = "biscuit-node", "correct horse battery staple"


def _need(*tools: str | None) -> None:
    if all(tools):
        return
    if REQUIRED:
        pytest.fail("BRIDGE_REQUIRE_BROKER is set but mosquitto/openssl is not installed")
    pytest.skip("needs the mosquitto broker (and openssl for the TLS test)")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Broker:
    """One Mosquitto process on a loopback port, started and stopped at will."""

    def __init__(
        self,
        directory: Path,
        *,
        certificate: tuple[Path, Path] | None = None,
        client_ca: Path | None = None,
    ) -> None:
        _need(MOSQUITTO, MOSQUITTO_PASSWD)
        self.port = _free_port()
        self.directory = directory
        self._process: subprocess.Popen[bytes] | None = None
        passwords = directory / "passwd"
        subprocess.run(
            [str(MOSQUITTO_PASSWD), "-b", "-c", str(passwords), USER, PASSWORD],
            check=True,
            capture_output=True,
        )
        lines = [
            f"listener {self.port} 127.0.0.1",
            "allow_anonymous false",
            f"password_file {passwords}",
            # Nothing survives a restart: what is retained afterwards is only
            # what a client published again.
            "persistence false",
            # Started as root (a container), Mosquitto would drop to its own
            # user and lose access to this directory. As anyone else the
            # option is ignored.
            f"user {getpass.getuser()}",
        ]
        if certificate is not None:
            lines += [f"certfile {certificate[0]}", f"keyfile {certificate[1]}"]
        if client_ca is not None:
            # Mutual TLS: no session without a certificate this CA signed.
            lines += [f"cafile {client_ca}", "require_certificate true"]
        self._config = directory / "mosquitto.conf"
        self._config.write_text("\n".join(lines) + "\n")

    def start(self) -> None:
        assert self._process is None
        with (self.directory / "broker.log").open("ab") as log:
            self._process = subprocess.Popen(
                [str(MOSQUITTO), "-c", str(self._config)], stdout=log, stderr=log
            )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                # "Unable to open config file" here, for a file this user just
                # wrote, is AppArmor confining the broker: see docs/testing.md.
                raise RuntimeError((self.directory / "broker.log").read_text())
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("the broker did not start listening")

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            process.terminate()
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(5)


@pytest.fixture
def broker(tmp_path):
    instance = Broker(tmp_path)
    yield instance
    instance.stop()


class Observer:
    """An independent client that records everything the broker delivers."""

    def __init__(self, port: int) -> None:
        self.messages: list[tuple[str, str, bool]] = []
        self._lock = threading.Lock()
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv311)
        self._client.username_pw_set(USER, PASSWORD)
        self._client.on_connect = lambda client, *_: client.subscribe("#", qos=1)
        self._client.on_message = self._record
        self._client.connect("127.0.0.1", port)
        self._client.loop_start()

    def _record(self, _client, _userdata, message) -> None:
        with self._lock:
            self.messages.append(
                (message.topic, message.payload.decode("utf-8", "replace"), bool(message.retain))
            )

    def latest(self, topic: str) -> str | None:
        with self._lock:
            found = [payload for seen, payload, _ in self.messages if seen == topic]
        return found[-1] if found else None

    def topics(self) -> set[str]:
        with self._lock:
            return {topic for topic, _, _ in self.messages}

    def announced(self) -> set[str]:
        """The discovery topics that hold an entity. An empty message takes one away."""
        return {topic for topic in self.topics() if "/config" in topic and self.latest(topic)}

    def all(self, topic: str) -> list[str]:
        with self._lock:
            return [payload for seen, payload, _ in self.messages if seen == topic]

    def publish(self, topic: str, payload: str | bytes, *, retain: bool = False) -> None:
        self._client.publish(topic, payload, qos=1, retain=retain).wait_for_publish(5)

    def close(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()


def _eventually(condition, timeout: float = 15.0, message: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {message}")


def _config(port: int, tmp_path: Path, **mqtt_settings) -> BridgeConfig:
    cfg = BridgeConfig()
    cfg.transport = "uart"  # no BLE adapter is involved in these tests
    cfg.mqtt.host = "127.0.0.1"
    cfg.mqtt.port = port
    cfg.mqtt.username = USER
    cfg.mqtt.password = PASSWORD
    cfg.mqtt.tls = False
    for key, value in mqtt_settings.items():
        setattr(cfg.mqtt, key, value)
    cfg.privacy.mac_hash_key = b"k" * 32
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    cfg.attacks.audit_log = str(tmp_path / "audit.jsonl")
    cfg.validate()
    return cfg


@pytest.fixture(autouse=True)
def _quick_retries(monkeypatch):
    # The real ceiling is a minute. Nothing here is about how long that is.
    monkeypatch.setattr(mqtt_publisher, "RECONNECT_MAX_DELAY", 2)


def _queued(publisher: MqttPublisher) -> int:
    return len(publisher._client._out_messages)


# -- starting without a broker -----------------------------------------------------


def test_the_bridge_starts_without_a_broker_and_joins_it_when_it_appears(broker, tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    connects = []
    publisher.set_connected_handler(lambda: connects.append(time.monotonic()))
    try:
        started = time.monotonic()
        publisher.connect()  # used to raise ConnectionRefusedError and end the process
        assert time.monotonic() - started < 1.0
        _eventually(lambda: "cannot connect" in caplog.text, 5, "the first failure to be logged")
        assert not publisher.is_connected and connects == []
        assert "ConnectionRefusedError" in caplog.text

        # Nothing published in the meantime is kept: not one message queued.
        for _ in range(500):
            publisher.publish_scan_state("wifi")
            publisher.publish_connected("AA:BB:CC:DD:EE:FF")
            publisher.publish_command_result({"ok": True})
        assert _queued(publisher) == 0

        broker.start()
        _eventually(lambda: publisher.is_connected, 15, "the bridge to join the broker")
        assert len(connects) == 1
        assert "connected to the MQTT broker after" in caplog.text

        observer = Observer(broker.port)
        try:
            _eventually(lambda: observer.latest(publisher.status_topic) == "online")
            _eventually(
                lambda: len(observer.announced()) == 7,
                message="the seven discovery configurations",
            )
            time.sleep(0.3)
            # What was published while the broker was away never arrives late.
            assert observer.latest(f"{publisher.base}/scan") is None
            assert observer.latest(f"{publisher.cmd_topic}/result") is None
        finally:
            observer.close()

        # A later outage is counted from one again: its first failure is news
        # (a warning), not attempt N+1 of an outage that ended long ago.
        def first_attempts() -> int:
            return sum("attempt 1," in record.getMessage() for record in caplog.records)

        assert first_attempts() == 1
        broker.stop()
        _eventually(lambda: first_attempts() == 2, 15, "the next outage to be counted afresh")
        assert not publisher.is_connected
    finally:
        publisher.disconnect()


def test_shutdown_is_prompt_when_the_broker_never_appeared(broker, tmp_path):
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    publisher.connect()
    time.sleep(1.5)  # into the back-off between attempts
    thread = publisher._client._thread
    assert thread is not None and thread.is_alive()
    started = time.monotonic()
    publisher.disconnect()
    assert time.monotonic() - started < 3.0
    assert not thread.is_alive()


# -- losing the broker and getting it back ----------------------------------------


def test_state_is_published_again_in_full_when_the_broker_comes_back(broker, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.mqtt")
    broker.start()
    cfg = _config(broker.port, tmp_path)
    publisher = MqttPublisher(cfg)
    runner = Runner(cfg, publisher)

    async def scenario():
        task = asyncio.create_task(runner.run())
        try:
            await asyncio.to_thread(_eventually, lambda: publisher.is_connected)
            runner._set_scan_state("wifi")
            assert runner.state_snapshot()["mqtt_connected"] is True
            # What the broker has not acknowledged when it goes is sent again, and counts below.
            await asyncio.to_thread(_eventually, lambda: _queued(publisher) == 0)

            await asyncio.to_thread(broker.stop)
            await asyncio.to_thread(_eventually, lambda: not publisher.is_connected)
            assert runner.state_snapshot()["mqtt_connected"] is False
            await asyncio.to_thread(_eventually, lambda: "connection lost" in caplog.text)
            # The node carries on while the broker is away, and its state moves.
            runner.connected = "AA:BB:CC:DD:EE:FF"
            runner.link.up("AA:BB:CC:DD:EE:FF")
            runner._set_scan_state("bt")
            assert _queued(publisher) == 0

            await asyncio.to_thread(broker.start)
            await asyncio.to_thread(_eventually, lambda: publisher.is_connected)
            observer = await asyncio.to_thread(Observer, broker.port)
            try:
                base = publisher.base
                # The broker kept nothing across its restart, so everything
                # retained here was stated again by the bridge: the current
                # state, not the state as it was when the connection died.
                await asyncio.to_thread(
                    _eventually, lambda: observer.latest(f"{base}/scan") == "bt"
                )
                await asyncio.to_thread(
                    _eventually, lambda: observer.latest(f"{base}/connected") == "AA:BB:CC:DD:EE:FF"
                )
                await asyncio.to_thread(
                    _eventually, lambda: observer.latest(f"{base}/link") == "connected"
                )
                await asyncio.to_thread(
                    _eventually, lambda: observer.latest(f"{base}/devices") == '{"devices": []}'
                )
                assert observer.latest(publisher.status_topic) == "online"

                # Commands are subscribed again too, not only state published.
                await asyncio.to_thread(observer.publish, publisher.cmd_topic, '{"command":"ping"}')
                await asyncio.to_thread(
                    _eventually,
                    lambda: observer.latest(f"{publisher.cmd_topic}/result") is not None,
                )
                result = json.loads(observer.latest(f"{publisher.cmd_topic}/result"))
                assert result["ok"] is True and result["state"]["scan_state"] == "bt"
            finally:
                await asyncio.to_thread(observer.close)
        finally:
            runner.stop()
            await task

    asyncio.run(scenario())
    # The run loop's own teardown said goodbye properly.
    assert not publisher.is_connected


def test_a_clean_shutdown_leaves_the_node_marked_offline(broker, tmp_path):
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    observer = Observer(broker.port)
    try:
        _eventually(lambda: observer.latest(publisher.status_topic) == "online")
        publisher.disconnect()
        # A clean DISCONNECT suppresses the Last Will, so this "offline" can
        # only be the one the bridge published itself before leaving.
        _eventually(lambda: observer.latest(publisher.status_topic) == "offline")
    finally:
        observer.close()


def test_a_bridge_that_dies_is_marked_offline_by_its_last_will(broker, tmp_path):
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    observer = Observer(broker.port)
    try:
        _eventually(lambda: observer.latest(publisher.status_topic) == "online")
        # The process vanishing: the socket closes with no DISCONNECT.
        publisher._closing = True
        publisher._client.loop_stop()
        publisher._client.socket().close()
        _eventually(lambda: observer.latest(publisher.status_topic) == "offline")
    finally:
        observer.close()


# -- a broker that says no ---------------------------------------------------------


def test_wrong_credentials_are_reported_and_the_node_never_shows_online(broker, tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path, password="not the password"))
    connects = []
    publisher.set_connected_handler(lambda: connects.append(1))
    observer = Observer(broker.port)
    try:
        publisher.connect()
        _eventually(lambda: "refused by the broker" in caplog.text, 10, "the refusal to be logged")
        # It keeps trying (a password can be corrected on the broker), with
        # back-off, and it is never taken for connected in the meantime.
        _eventually(lambda: caplog.text.count("refused by the broker") >= 2, 10, "a second attempt")
        assert not publisher.is_connected and connects == []
        assert observer.latest(publisher.status_topic) is None
        # The reason is in the log. The password is not.
        assert "not the password" not in caplog.text and PASSWORD not in caplog.text
        # One line per attempt: the broker hanging up after its refusal is not
        # reported as a second, different failure.
        assert "before the broker accepted" not in caplog.text
        attempts = [r.getMessage() for r in caplog.records if "cannot connect" in r.getMessage()]
        assert all("refused by the broker" in line for line in attempts)
        assert sum("attempt 1," in line for line in attempts) == 1
    finally:
        publisher.disconnect()
        observer.close()


def test_a_broker_that_refuses_the_protocol_version_is_tried_again(broker, tmp_path, caplog):
    """One failed attempt like any other, also where nothing listens a moment later."""
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    listener = socket.create_server(("127.0.0.1", broker.port))
    publisher.connect()
    try:
        for attempt in (1, 2):
            with listener:
                listener.settimeout(10)
                connection, _ = listener.accept()
            with connection:
                asked = connection.recv(1024)
                assert asked[2:9] == b"\x00\x04MQTT\x04", "asked with MQTT 3.1.1"
                connection.sendall(b"\x20\x02\x00\x01")  # refused: this protocol version
            _eventually(
                lambda n=attempt: caplog.text.count("Unsupported protocol version") >= n,
                10,
                "the refusal to be logged",
            )
            if attempt == 1:
                listener = socket.create_server(("127.0.0.1", broker.port))
        broker.start()
        _eventually(lambda: publisher.is_connected, 15, "the connection to a sound broker")
    finally:
        listener.close()
        publisher.disconnect()


# -- the broker Home Assistant announces ----------------------------------------------
#
# The homeassistant profile takes the broker from the Supervisor's service
# registry, before every attempt, and connects only to an address it has
# checked to be inside the host. The registry is a function here; the broker
# and everything between the bridge and it are real.

SHARED = "the Supervisor's shared service account"


class Registry:
    """What the Supervisor would answer, changed at will, with every read counted."""

    def __init__(self, answer: supervisor.MqttService | Exception) -> None:
        self.answer = answer
        self.reads = 0

    def __call__(self) -> supervisor.MqttService:
        self.reads += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _entry(port: int, *, host: str = "localhost", password: str = PASSWORD):
    return supervisor.MqttService("core_mosquitto", host, port, False, USER, password)


def _announced(broker: Broker, tmp_path: Path, registry: Registry) -> MqttPublisher:
    # The operator's own host and port are for the tls profile; they point
    # nowhere here, so a connection can only come from the registry's entry.
    cfg = _config(
        1, tmp_path, connection="homeassistant", host="tls-profile.invalid", password="", tls=True
    )
    return MqttPublisher(cfg, service=registry)


@pytest.fixture
def host_is_loopback(monkeypatch):
    # The test broker is on loopback, so for these tests "inside the host"
    # is loopback. The check itself runs unchanged.
    monkeypatch.setattr(preflight, "HOST_INTERNAL_NETWORK", preflight.LOOPBACK)


def test_the_announced_broker_is_joined_with_the_account_it_announces(
    broker, tmp_path, caplog, host_is_loopback
):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    broker.start()
    registry = Registry(_entry(broker.port))
    publisher = _announced(broker, tmp_path, registry)
    observer = Observer(broker.port)
    try:
        publisher.connect()
        _eventually(lambda: publisher.is_connected, 15, "the bridge to join the announced broker")
        assert registry.reads == 1
        assert (publisher.profile, publisher.tier) == ("homeassistant", "local")
        assert publisher.shared_account is True and publisher.findings == ()
        # The tier is published where Home Assistant shows the node.
        _eventually(lambda: observer.latest(f"{publisher.base}/connection") == "local")
        # Said at every start, as a warning, without the password.
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any(
            f"plain MQTT to localhost:{broker.port}" in line and SHARED in line for line in warnings
        )
        assert PASSWORD not in caplog.text
    finally:
        publisher.disconnect()
        observer.close()


def test_no_announced_broker_is_a_finding_until_one_appears(
    broker, tmp_path, caplog, host_is_loopback
):
    # The Mosquitto app removes its entry while it is stopped and writes it
    # again when it starts. This app must not need a restart to notice.
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    broker.start()
    registry = Registry(supervisor.ServiceUnavailable(supervisor.NOT_ANNOUNCED))
    publisher = _announced(broker, tmp_path, registry)
    try:
        publisher.connect()
        _eventually(lambda: registry.reads >= 3, 15, "the registry to be read again")
        assert [finding.code for finding in publisher.findings] == ["MQTT-01"]
        assert publisher.findings[0].rechecked is True and not publisher.is_connected
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        # Once, however many attempts there were.
        assert len(errors) == 1 and errors[0].startswith("set-up needed [MQTT-01] ")
        assert "checking again" in errors[0]

        registry.answer = _entry(broker.port)
        _eventually(lambda: publisher.is_connected, 15, "the bridge to join the broker")
        assert publisher.findings == ()
    finally:
        publisher.disconnect()


def test_an_announced_address_outside_the_host_gets_no_connection_and_no_credential(
    tmp_path, caplog
):
    # The real rule, unpatched: loopback is not the host's internal network,
    # so this listener stands in for a broker on any address outside it.
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    _need(MOSQUITTO, MOSQUITTO_PASSWD)
    with socket.socket() as elsewhere:
        elsewhere.bind(("127.0.0.1", 0))
        elsewhere.listen()
        elsewhere.settimeout(0.2)
        port = elsewhere.getsockname()[1]
        registry = Registry(_entry(port, host="127.0.0.1"))
        cfg = _config(1, tmp_path, connection="homeassistant", password="", tls=True)
        publisher = MqttPublisher(cfg, service=registry)
        try:
            publisher.connect()
            _eventually(lambda: registry.reads >= 2, 15, "a second attempt")
            with pytest.raises(TimeoutError):
                elsewhere.accept()
            assert not publisher.is_connected
            assert "127.0.0.1 resolves to 127.0.0.1, which is outside 172.30.32.0/23" in caplog.text
            assert "sending no credential" in caplog.text and PASSWORD not in caplog.text
        finally:
            publisher.disconnect()


def test_the_announced_account_is_read_again_after_the_broker_refuses_it(
    broker, tmp_path, caplog, host_is_loopback
):
    # A reinstalled broker app announces a new password. The next attempt
    # must use it, not the one read at start.
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    broker.start()
    registry = Registry(_entry(broker.port, password="the password before the reinstall"))
    publisher = _announced(broker, tmp_path, registry)
    try:
        publisher.connect()
        _eventually(lambda: "refused by the broker" in caplog.text, 10, "the refusal")
        registry.answer = _entry(broker.port)
        _eventually(lambda: publisher.is_connected, 15, "the bridge to join with the new account")
        assert "the password before the reinstall" not in caplog.text
    finally:
        publisher.disconnect()


def test_a_defect_while_reading_the_registry_does_not_end_the_retries(tmp_path, caplog):
    # An exception that is not a connection error would end paho's network
    # thread without a word, and the bridge would never connect again.
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    registry = Registry(RuntimeError("a defect, not an answer"))
    cfg = _config(1, tmp_path, connection="homeassistant", password="", tls=True)
    publisher = MqttPublisher(cfg, service=registry)
    try:
        publisher.connect()
        _eventually(lambda: registry.reads >= 3, 15, "the attempts to go on")
        assert "could not prepare the connection attempt (RuntimeError)" in caplog.text
        assert not publisher.is_connected
    finally:
        publisher.disconnect()


def test_a_login_made_for_the_node_is_used_on_the_announced_broker(
    broker, tmp_path, host_is_loopback
):
    broker.start()
    registry = Registry(
        supervisor.MqttService("core_mosquitto", "localhost", broker.port, False, "addons", "x")
    )
    cfg = _config(
        1, tmp_path, connection="homeassistant", username=USER, password=PASSWORD, tls=True
    )
    publisher = MqttPublisher(cfg, service=registry)
    try:
        publisher.connect()
        # Joined with its own account: the announced one ("addons") would
        # have been refused by this broker.
        _eventually(lambda: publisher.is_connected, 15, "the bridge to join with its own account")
        assert publisher.shared_account is False and publisher.tier == "local"
    finally:
        publisher.disconnect()


# -- TLS ----------------------------------------------------------------------------


def _certificate(directory: Path, name: str) -> tuple[Path, Path]:
    _need(OPENSSL)
    certificate, key = directory / f"{name}.crt", directory / f"{name}.key"
    subprocess.run(
        [
            str(OPENSSL),
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            f"/CN={name}",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(certificate),
        ],
        check=True,
        capture_output=True,
    )
    return certificate, key


def test_retrying_never_relaxes_certificate_verification(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    real = _certificate(tmp_path, "broker")
    other, _ = _certificate(tmp_path, "someone-else")
    broker = Broker(tmp_path, certificate=real)
    broker.start()
    try:
        # A broker whose certificate does not chain to the configured CA: every
        # attempt fails in the handshake, before any credential is sent, and
        # no number of retries changes that.
        distrusting = MqttPublisher(
            _config(broker.port, tmp_path, tls=True, ca_cert=str(other), password="sent-to-nobody")
        )
        distrusting.connect()
        try:
            _eventually(
                lambda: caplog.text.count("cannot connect") >= 3, 15, "three failed handshakes"
            )
            assert "SSLCertVerificationError" in caplog.text
            assert not distrusting.is_connected
        finally:
            distrusting.disconnect()
        assert "sent-to-nobody" not in (tmp_path / "broker.log").read_text()

        # The control: the same broker, the right CA, and it connects.
        trusting = MqttPublisher(_config(broker.port, tmp_path, tls=True, ca_cert=str(real[0])))
        trusting.connect()
        try:
            _eventually(lambda: trusting.is_connected, 10, "the verified connection")
        finally:
            trusting.disconnect()
    finally:
        broker.stop()


def test_a_broker_that_wants_a_client_certificate_is_reported_not_met_with_silence(
    tmp_path, caplog
):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    server = _certificate(tmp_path, "broker")
    node = _certificate(tmp_path, "node")
    broker = Broker(tmp_path, certificate=server, client_ca=node[0])
    broker.start()
    try:
        # No client certificate. Under TLS 1.3 the handshake completes as far
        # as the client can tell and the broker's verdict arrives afterwards,
        # so no connection attempt fails and no CONNACK refuses: the session
        # just ends. That used to leave the log at "connecting" for ever.
        bare = MqttPublisher(
            _config(broker.port, tmp_path, tls=True, ca_cert=str(server[0]), password="unseen")
        )
        connects = []
        bare.set_connected_handler(lambda: connects.append(1))
        bare.connect()
        try:
            _eventually(
                lambda: caplog.text.count("before the broker accepted the session") >= 2,
                15,
                "two dropped sessions to be reported",
            )
            assert not bare.is_connected and connects == []
            reported = [r for r in caplog.records if "before the broker accepted" in r.getMessage()]
            # The first is a warning naming the cause the TLS library gave, and
            # attempts are numbered as for any other failure.
            assert reported[0].levelno == logging.WARNING
            assert "attempt 1," in reported[0].getMessage()
            assert "attempt 2," in reported[1].getMessage()
            assert "certificate" in reported[0].getMessage().lower()
            assert "failed to receive on socket" not in caplog.text
        finally:
            bare.disconnect()
        # The CONNECT packet, and so the password, never reached the broker.
        assert "unseen" not in (tmp_path / "broker.log").read_text()
        assert "unseen" not in caplog.text

        # The control: the same broker, with the certificate it asks for.
        caplog.clear()
        presenting = MqttPublisher(
            _config(
                broker.port,
                tmp_path,
                tls=True,
                ca_cert=str(server[0]),
                client_cert=str(node[0]),
                client_key=str(node[1]),
            )
        )
        presenting.connect()
        try:
            _eventually(lambda: presenting.is_connected, 10, "the mutual TLS connection")
            assert "cannot connect" not in caplog.text
        finally:
            presenting.disconnect()
        # Leaving on purpose is not a failure either.
        assert "before the broker accepted" not in caplog.text
    finally:
        broker.stop()


# -- the topic tree -------------------------------------------------------------------


def test_what_the_bridge_publishes_and_where(broker, tmp_path):
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    observer = Observer(broker.port)
    try:
        _eventually(lambda: observer.latest(publisher.status_topic) == "online")
        base = publisher.base
        assert base == "biscuit/node-01"
        policy = Policy(MacMode.HASHED, b"k" * 32, min_rssi=-90, ref_key=b"r" * 16)
        for line in (
            "DATA:BT:Speaker,AA:BB:CC:DD:EE:FF,-60,BLE",
            "DATA:AP:MyNet,aa:bb:cc:dd:ee:ff,36,-40,[WPA2-PSK]",
            "DATA:STA:11:22:33:44:55:66,aa:bb:cc:dd:ee:ff,36,-61",
        ):
            publisher.publish_sighting(sighting(parse_line(line), policy))
        publisher.publish_telemetry(
            parse_line('{"v":1,"c5Connected":true,"temperatureC":41,"near":"11:22:33:44:55:66"}')
        )
        publisher.publish_devices([{"address": "AA:BB:CC:DD:EE:FF", "name": "Biscuit"}])
        publisher.publish_connected("AA:BB:CC:DD:EE:FF")
        publisher.publish_scan_state("wifi")
        publisher.publish_command_result({"ok": True, "command": "ping"})
        _eventually(lambda: observer.latest(f"{base}/cmd/result") is not None)
        _eventually(lambda: observer.latest(f"{base}/observation/ap") is not None)

        bluetooth = json.loads(observer.latest(f"{base}/observation/bt"))
        assert bluetooth.pop("ts")
        # The pseudonymised id goes out; the address the node saw does not.
        assert bluetooth == {
            "id": pseudonymise("AA:BB:CC:DD:EE:FF", MacMode.HASHED, b"k" * 32),
            "name": "Speaker",
            "rssi": -60,
            "type": "BLE",
        }
        assert json.loads(observer.latest(f"{base}/observation/ap"))["ssid"] == "MyNet"
        station = json.loads(observer.latest(f"{base}/observation/sta"))
        assert station.pop("ts")
        assert station == {
            "id": pseudonymise("11:22:33:44:55:66", MacMode.HASHED, b"k" * 32),
            "bssid": "AA:BB:CC:DD:EE:FF",
            "channel": 36,
            "band": "5GHz",
            "rssi": -61,
        }
        assert json.loads(observer.latest(f"{base}/telemetry")) == {
            "v": 1,
            "c5Connected": True,
            "temperatureC": 41,
        }
        assert json.loads(observer.latest(f"{base}/devices"))["devices"][0]["name"] == "Biscuit"
        assert observer.latest(f"{base}/connected") == "AA:BB:CC:DD:EE:FF"
        assert observer.latest(f"{base}/scan") == "wifi"
        assert json.loads(observer.latest(f"{base}/cmd/result")) == {"ok": True, "command": "ping"}

        # Every discovery configuration names the availability topic the Last
        # Will is on, so Home Assistant greys the entities out with the node.
        # (An empty payload on a config topic is a removal, not a
        # configuration: see the upload receiver's entities below.)
        configs = {
            topic: json.loads(payload)
            for topic, payload, _ in observer.messages
            if topic.startswith("homeassistant/") and topic.endswith("/config") and payload
        }
        assert len(configs) == 7
        # The tier of this connection is an entity too: here plain MQTT to a
        # broker on this machine, which is "local", and said so.
        assert observer.latest(f"{base}/connection") == "local"
        tier = configs["homeassistant/sensor/biscuit_node-01/broker_connection/config"]
        assert tier["state_topic"] == f"{base}/connection"
        assert tier["entity_category"] == "diagnostic"
        for topic, config in configs.items():
            assert config["unique_id"].startswith("biscuit_node-01_"), topic
            if "/binary_sensor/" not in topic:
                assert config["availability_topic"] == publisher.status_topic
    finally:
        publisher.disconnect()
        observer.close()


# -- the upload receiver's entities ------------------------------------------------

RECEIVER_SOCKET = "/run/wardrive-receiver/admin.sock"
RECEIVER_STATUS = {
    "sources": 2,
    "accepted_since_start": 7,
    "archive_bytes": 900,
    "index_bytes": 100,
    "max_archive_bytes": 4096,
    "uploads": 41,
    "observations": 123456,
    "integrity_warnings": 0,
    "quarantined": 3,
}


class Counters:
    """Stands in for the receiver's admin client: answers with these numbers."""

    def __init__(self) -> None:
        self.answer = dict(RECEIVER_STATUS)

    async def status(self) -> dict[str, int]:
        return dict(self.answer)


def _retained(port: int, settle: float = 1.0) -> dict[str, str]:
    """What a client that connects now is handed: the broker's retained messages."""
    observer = Observer(port)
    try:
        time.sleep(settle)
        return {topic: payload for topic, payload, retained in observer.messages if retained}
    finally:
        observer.close()


def test_the_receivers_numbers_are_retained_and_restated_when_the_broker_comes_back(
    broker, tmp_path
):
    broker.start()
    cfg = _config(broker.port, tmp_path)
    cfg.receiver.admin_socket = RECEIVER_SOCKET
    publisher = MqttPublisher(cfg)
    runner = Runner(cfg, publisher, receiver_status=Counters())
    base = publisher.base

    def everything_is_out() -> bool:
        """The numbers, which come last, have reached the broker.

        The publisher counts as connected a moment before, and a client that is
        there already gets them as news and not as retained.
        """
        return f"{base}/receiver/state" in _retained(broker.port)

    def stated(retained: dict[str, str]) -> None:
        assert retained[f"{base}/receiver/status"] == "online"
        state = json.loads(retained[f"{base}/receiver/state"])
        assert state["uploads"] == 41 and state["nodes"] == 2
        assert state["archive_used_percent"] == 24.4
        announced = [topic for topic in retained if "/receiver_" in topic]
        assert len(announced) == 10
        for topic in announced:
            assert topic.startswith("homeassistant/") and "/biscuit_node-01/" in topic
            assert json.loads(retained[topic])["device"]["via_device"] == "biscuit_node-01"

    async def scenario():
        task = asyncio.create_task(runner.run())
        try:
            await asyncio.to_thread(_eventually, lambda: publisher.is_connected)
            await asyncio.to_thread(_eventually, lambda: runner._receiver.available is True)
            await asyncio.to_thread(_eventually, everything_is_out)
            stated(await asyncio.to_thread(_retained, broker.port))

            # The broker keeps nothing across a restart, and the next poll is
            # a minute away: what is retained afterwards was stated again on
            # the reconnect.
            await asyncio.to_thread(broker.stop)
            await asyncio.to_thread(_eventually, lambda: not publisher.is_connected)
            await asyncio.to_thread(broker.start)
            await asyncio.to_thread(_eventually, lambda: publisher.is_connected)
            await asyncio.to_thread(_eventually, everything_is_out)
            stated(await asyncio.to_thread(_retained, broker.port))
        finally:
            runner.stop()
            await task

    asyncio.run(scenario())


def test_switching_the_receiver_off_withdraws_everything_it_had_retained(broker, tmp_path):
    def about_the_receiver() -> list[str]:
        return [topic for topic in _retained(broker.port) if "/receiver" in topic]

    broker.start()
    with_receiver = _config(broker.port, tmp_path)
    with_receiver.receiver.admin_socket = RECEIVER_SOCKET
    publisher = MqttPublisher(with_receiver)
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    publisher.publish_receiver_available(True)
    publisher.publish_receiver_state({"uploads": 41})
    try:
        # Connected comes before the announcements: asked again until they are there.
        _eventually(lambda: len(about_the_receiver()) == 10 + 2, message="the announcements")
    finally:
        publisher.disconnect()

    # The same node, started again with the receiver switched off.
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    try:
        _eventually(lambda: about_the_receiver() == [], message="the withdrawal")
        after = _retained(broker.port)
    finally:
        publisher.disconnect()
    assert [topic for topic in after if "/receiver" in topic] == []
    # The node's own entities and state are untouched.
    assert len([topic for topic in after if topic.endswith("/config")]) == 7
    assert after[publisher.status_topic] == "online"


# -- what arrives on the command topic -------------------------------------------------
#
# Whoever may publish there chooses the bytes. The rule under test: whatever they
# are, the commands behind them are still taken, over MQTT and from the interface.


class Link:
    """Stands in for the Bluetooth link: records the frames a Biscuit would get."""

    is_connected = True

    def __init__(self, runner: Runner | None = None) -> None:
        self.sent: list[str] = []
        self._runner = runner

    async def send(self, frame: str) -> None:
        self.sent.append(frame)
        if self._runner is not None and "stop" in frame:  # it confirms its stops
            self._runner._on_line(f"RSP:{frame.split(':')[1]}:OK")

    async def disconnect(self) -> None:
        self.is_connected = False


def _takes_commands(observer: Observer, publisher: MqttPublisher, *, connection: int = 1) -> None:
    """Wait until the broker has the bridge's subscription to the command topic.

    ``is_connected`` is a moment too early. The discovery configurations are
    sent right after the subscription, and a broker works in order.
    """
    topic = f"homeassistant/sensor/biscuit_{publisher.cfg.node.node_id}/scan/config"
    _eventually(lambda: len(observer.all(topic)) >= connection, message="the subscription")


def _nested(depth: int) -> str:
    return '{"command": ' + "[" * depth + "]" * depth + "}"


NOT_COMMANDS = {
    "a number": ("1", "payload_not_object"),
    "a long number": ("1" * 4096, "payload_not_object"),
    "an array": ("[]", "payload_not_object"),
    "null": ("null", "payload_not_object"),
    "true": ("true", "payload_not_object"),
    "a string": ('"x"', "payload_not_object"),
    "not a number": ('{"command": "ping", "x": NaN}', "invalid_json"),
    "infinity": ('{"command": "set_min_rssi", "value": -Infinity}', "invalid_json"),
    "a number too large for a float": (
        '{"command": "set_min_rssi", "value": 1e999}',
        "invalid_json",
    ),
    "half an object": ("{", "invalid_json"),
    "words": ("stop", "invalid_json"),
    "not UTF-8": (b"\xff\xfe{}", "invalid_json"),
    "nested just too deep": (_nested(8), "invalid_json"),
    "nested as deep as fits": (_nested(2000), "invalid_json"),
    "brackets only, as many as fit": ("[" * 4096, "invalid_json"),
    "100 kB of brackets": ("[" * 100_000, "command_too_long"),
    "one byte too long": (
        json.dumps({"command": "ping", "note": "x" * (4097 - 31)}),
        "command_too_long",
    ),
    "5 KiB of valid JSON": (
        json.dumps({"command": "ping", "note": "x" * 5120}),
        "command_too_long",
    ),
}


@pytest.mark.parametrize(("message", "reason"), NOT_COMMANDS.values(), ids=NOT_COMMANDS.keys())
def test_what_is_not_a_command_is_refused_and_the_next_one_is_taken(
    broker, tmp_path, caplog, message, reason
):
    test_utils = pytest.importorskip("aiohttp.test_utils")
    from biscuit_bridge.webui import build_app

    broker.start()
    cfg = _config(broker.port, tmp_path)
    publisher = MqttPublisher(cfg)
    runner = Runner(cfg, publisher)
    link = Link()
    answers = f"{publisher.cmd_topic}/result"

    async def scenario():
        running = asyncio.create_task(runner.run())
        observer = await asyncio.to_thread(Observer, broker.port)
        interface = test_utils.TestClient(test_utils.TestServer(build_app(runner)))
        await interface.start_server()
        try:
            await asyncio.to_thread(_takes_commands, observer, publisher)
            runner._ble = link  # type: ignore[assignment]
            await asyncio.to_thread(observer.publish, publisher.cmd_topic, message)
            await asyncio.to_thread(observer.publish, publisher.cmd_topic, '{"command":"ping"}')
            await asyncio.to_thread(
                _eventually, lambda: '"command": "ping"' in (observer.latest(answers) or "")
            )
            stop = await interface.post(
                "/app/api/control/devices/local/command",
                json={"command": "run", "key": "stopscan"},
                headers={"X-Cookie-Jar-Request": "1"},
            )
            assert stop.status == 202
            await asyncio.to_thread(_eventually, lambda: link.sent == ["CMD:stopscan:"])
            assert publisher._client._thread.is_alive()
            await asyncio.to_thread(_eventually, lambda: len(observer.all(answers)) == 3)
            return observer.all(answers)
        finally:
            await interface.close()
            runner.stop()
            exit_code = await running
            await asyncio.to_thread(observer.close)
            assert not exit_code

    refusal, ping, stopped = [json.loads(answer) for answer in asyncio.run(scenario())]
    assert refusal == {"ok": False, "command": None, "error": reason}
    assert ping["ok"] is True and stopped["sent"] == "CMD:stopscan:"
    assert publisher.refused_commands == {reason: 1}
    lines = [r.getMessage() for r in caplog.records if "refused a message" in r.getMessage()]
    assert len(lines) == 1 and reason in lines[0]
    # Neither the log nor the answer repeats what was sent.
    assert "xxxx" not in caplog.text and "[[[[" not in caplog.text


def test_the_command_topic_takes_what_is_for_everyone_and_nothing_else(broker, tmp_path):
    # One of each class (ADR-0036), through a real broker. Every command there is, by
    # every way in, is in test_interlock_matrix.py.
    broker.start()
    cfg = _config(broker.port, tmp_path)
    cfg.attacks.enabled = True
    cfg.attacks.audit_log = str(tmp_path / "audit.jsonl")
    cfg.legal.require_acceptance = False
    publisher = MqttPublisher(cfg)
    runner = Runner(cfg, publisher)
    link = Link(runner)
    answers = f"{publisher.cmd_topic}/result"
    refused = {
        "sniff_pmkid": "not_accepted_over_mqtt",
        "wardrive": "not_accepted_over_mqtt",
        "portal_list": "not_accepted_over_mqtt",
        "atk_rickroll": "attack_not_accepted_over_mqtt",
    }

    async def scenario():
        running = asyncio.create_task(runner.run())
        observer = await asyncio.to_thread(Observer, broker.port)
        try:
            await asyncio.to_thread(_takes_commands, observer, publisher)
            runner._ble = link  # type: ignore[assignment]
            for key in ["scan_all", *refused, "portal_stop"]:
                message = json.dumps({"command": "run", "key": key, "confirm": key})
                await asyncio.to_thread(observer.publish, publisher.cmd_topic, message)
            await asyncio.to_thread(_eventually, lambda: len(observer.all(answers)) == 6)
            return [json.loads(answer) for answer in observer.all(answers)]
        finally:
            runner.stop()
            await running
            await asyncio.to_thread(observer.close)

    first, *between, last = asyncio.run(scenario())
    assert first["ok"] is True and last["ok"] is True
    assert [answer["error"] for answer in between] == list(refused.values())
    # The last one is the bridge's own, before it lets go (ADR-0047).
    assert link.sent == ["CMD:scanall:", "CMD:portalstop:", "CMD:stopscan:"]


def test_a_command_of_the_longest_kind_is_taken(broker, tmp_path):
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    received = []
    publisher.set_command_handler(received.append)
    publisher.connect()
    observer = Observer(broker.port)
    # As long as is allowed, to the byte, and as deep.
    longest = {"command": "run", "key": "x", "note": "[{" * 1000 + '"\\', "deep": [[[[[[[]]]]]]]}
    longest["pad"] = "x" * (4096 - len(json.dumps({**longest, "pad": ""})))
    try:
        assert len(json.dumps(longest)) == 4096
        _takes_commands(observer, publisher)
        observer.publish(publisher.cmd_topic, json.dumps(longest))
        _eventually(lambda: received == [longest])
        assert not publisher.refused_commands
    finally:
        publisher.disconnect()
        observer.close()


def test_a_command_the_broker_has_kept_is_not_carried_out(broker, tmp_path, caplog):
    """A retained message comes back at every connection: it is not asked for now."""
    broker.start()
    observer = Observer(broker.port)
    cfg = _config(broker.port, tmp_path)
    topic = MqttPublisher(cfg).cmd_topic
    observer.publish(topic, '{"command": "ping"}', retain=True)

    publisher = MqttPublisher(cfg)
    received = []
    publisher.set_command_handler(received.append)
    publisher.connect()
    try:
        # At the start, and again after a lost connection.
        _eventually(lambda: publisher.refused_commands["retained_not_accepted"] == 1)
        publisher._client.socket().shutdown(socket.SHUT_RDWR)
        _eventually(lambda: publisher.refused_commands["retained_not_accepted"] == 2)
        assert received == []
        assert "publish commands without the retain flag" in caplog.text
        assert json.loads(observer.latest(f"{topic}/result")) == {
            "ok": False,
            "command": None,
            "error": "retained_not_accepted",
        }

        # An empty retained message removes it, and is not a command either.
        observer.publish(topic, "", retain=True)
        observer.publish(topic, '{"command": "get_status"}')
        _eventually(lambda: received == [{"command": "get_status"}])
        publisher._client.socket().shutdown(socket.SHUT_RDWR)
        _takes_commands(observer, publisher, connection=3)
        observer.publish(topic, '{"command": "ping"}')
        _eventually(lambda: received == [{"command": "get_status"}, {"command": "ping"}])
        assert sum(publisher.refused_commands.values()) == 2
    finally:
        publisher.disconnect()
        observer.close()


def _properties(**values) -> Properties:
    properties = Properties(PacketTypes.PUBLISH)
    for name, value in values.items():
        setattr(properties, name, value)
    return properties


@pytest.mark.parametrize(
    ("properties", "retain"),
    [
        (_properties(UserProperty=("a", "\ufeff")), True),
        (_properties(ResponseTopic="\ufeff"), True),
        (_properties(ContentType="\ufeff"), False),
        (_properties(UserProperty=[("", "")] * 95_000), False),
    ],
    ids=["user property", "response topic", "content type", "very many"],
)
def test_what_a_publisher_puts_beside_a_command_does_not_reach_the_bridge(
    broker, tmp_path, caplog, properties, retain
):
    """MQTT 5 properties are the publisher's choice too, and no check of ours sees them."""
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    received = []
    publisher.set_command_handler(received.append)
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
    client.username_pw_set(USER, PASSWORD)
    client.connect("127.0.0.1", broker.port)
    client.loop_start()
    observer = Observer(broker.port)
    try:

        def send(payload: str, **options) -> None:
            info = client.publish(publisher.cmd_topic, payload, qos=1, **options)
            info.wait_for_publish(5)
            assert info.is_published()

        if retain:
            # Kept by the broker, so it is there at every connection.
            send('{"command": "get_status"}', retain=True, properties=properties)
        publisher.connect()
        _takes_commands(observer, publisher)
        if not retain:
            send('{"command": "get_status"}', properties=properties)
        send('{"command": "ping"}')
        _eventually(lambda: {"command": "ping"} in received, timeout=10)
        assert received == [*([] if retain else [{"command": "get_status"}]), {"command": "ping"}]
        assert publisher.refused_commands["retained_not_accepted"] == int(retain)
        assert "connection lost" not in caplog.text
    finally:
        publisher.disconnect()
        observer.close()
        client.disconnect()
        client.loop_stop()


def test_a_fault_while_a_command_is_handed_over_does_not_end_the_connection(
    broker, tmp_path, caplog
):
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    received = []

    def handler(command):
        if not received:
            received.append("fault")
            raise RuntimeError("the loop is gone")
        received.append(command)

    publisher.set_command_handler(handler)
    publisher.connect()
    observer = Observer(broker.port)
    try:
        _takes_commands(observer, publisher)
        observer.publish(publisher.cmd_topic, '{"command": "ping"}')
        observer.publish(publisher.cmd_topic, '{"command": "ping"}')
        _eventually(lambda: received == ["fault", {"command": "ping"}])
        assert publisher._client._thread.is_alive()
        assert "could not be handled" in caplog.text and "the loop is gone" in caplog.text
    finally:
        publisher.disconnect()
        observer.close()


# -- no broker needed ------------------------------------------------------------------


def test_failures_are_logged_when_they_are_news_and_thinned_when_they_are_not(tmp_path, caplog):
    publisher = MqttPublisher(_config(1, tmp_path))
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    for _ in range(9):
        publisher._note_failure("ConnectionRefusedError: Connection refused")
    levels = [record.levelname for record in caplog.records]
    # Attempts 1, 2, 4 and 8 are warnings; the rest are debug.
    assert levels == [
        "WARNING",
        "WARNING",
        "DEBUG",
        "WARNING",
        "DEBUG",
        "DEBUG",
        "DEBUG",
        "WARNING",
        "DEBUG",
    ]
    caplog.clear()
    # A different fault is news whatever the count.
    publisher._note_failure("gaierror: Name or service not known")
    assert caplog.records[0].levelname == "WARNING"
    assert "attempt 10" in caplog.text and "127.0.0.1:1" in caplog.text


def test_refusals_are_all_counted_and_logged_less_and_less(tmp_path, caplog):
    publisher = MqttPublisher(_config(1, tmp_path))
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.mqtt")
    for _ in range(9):
        publisher._refuse_command("invalid_json")
    publisher._refuse_command("command_too_long")
    assert publisher.refused_commands == {"invalid_json": 9, "command_too_long": 1}
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    # The 1st, 2nd, 4th and 8th of one kind, and the first of another.
    assert [line.rsplit("(", 1)[1] for line in warned] == [
        *(f"invalid_json, {n} since the start)" for n in (1, 2, 4, 8)),
        "command_too_long, 1 since the start)",
    ]


@pytest.mark.parametrize(
    ("error", "described"),
    [
        (
            ConnectionRefusedError(111, "Connection refused"),
            "ConnectionRefusedError: Connection refused",
        ),
        (socket.gaierror(-2, "Name or service not known"), "gaierror: Name or service not known"),
        (TimeoutError("timed out"), "TimeoutError: timed out"),
        (TimeoutError(), "TimeoutError: timed out"),
        (OSError(), "OSError: no detail"),
        (ssl.SSLError(1, "[SSL] wrong version number"), "SSLError: [SSL] wrong version number"),
    ],
)
def test_a_failed_attempt_is_described_in_one_line(error, described):
    assert describe_connect_error(error) == described


def test_a_certificate_failure_is_described_by_its_verification_message():
    error = ssl.SSLCertVerificationError(1, "certificate verify failed")
    error.verify_message = "unable to get local issuer certificate"
    assert describe_connect_error(error) == (
        "SSLCertVerificationError: unable to get local issuer certificate"
    )


def test_publishing_without_a_connection_is_refused_not_queued(tmp_path):
    publisher = MqttPublisher(_config(1, tmp_path))
    assert publisher._publish("biscuit/node-01/scan", "wifi", qos=1, retain=True) is False
    publisher.publish_devices([{"address": "AA:BB:CC:DD:EE:FF"}])
    assert _queued(publisher) == 0 and not publisher.is_connected
    # And should something slip through between a connection dying and that
    # being noticed, paho's own queue is bounded too.
    assert publisher._client._max_queued_messages == mqtt_publisher.MAX_QUEUED_MESSAGES
