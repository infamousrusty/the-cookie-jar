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

from biscuit_bridge import mqtt_publisher
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.mqtt_publisher import MqttPublisher, describe_connect_error
from biscuit_bridge.parser import parse_line
from biscuit_bridge.runner import Runner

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
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, protocol=mqtt.MQTTv5)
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

    def publish(self, topic: str, payload: str) -> None:
        self._client.publish(topic, payload, qos=1).wait_for_publish(5)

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
                lambda: sum("/config" in topic for topic in observer.topics()) == 5,
                message="the five discovery configurations",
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

            await asyncio.to_thread(broker.stop)
            await asyncio.to_thread(_eventually, lambda: not publisher.is_connected)
            assert runner.state_snapshot()["mqtt_connected"] is False
            assert "connection lost" in caplog.text
            # The node carries on while the broker is away, and its state moves.
            runner.connected = "AA:BB:CC:DD:EE:FF"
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
        publisher.publish_observation(
            parse_line("DATA:BT:Speaker,AA:BB:CC:DD:EE:FF,-60,BLE"), "id-1"
        )
        publisher.publish_ap(parse_line("DATA:AP:MyNet,aa:bb:cc:dd:ee:ff,36,-40,[WPA2-PSK]"))
        publisher.publish_sta(parse_line("DATA:STA:11:22:33:44:55:66,-61,aa:bb:cc:dd:ee:ff"))
        publisher.publish_telemetry(parse_line('{"v":1,"c5Connected":true,"temperatureC":41}'))
        publisher.publish_devices([{"address": "AA:BB:CC:DD:EE:FF", "name": "Biscuit"}])
        publisher.publish_connected("AA:BB:CC:DD:EE:FF")
        publisher.publish_scan_state("wifi")
        publisher.publish_command_result({"ok": True, "command": "ping"})
        _eventually(lambda: observer.latest(f"{base}/cmd/result") is not None)
        _eventually(lambda: observer.latest(f"{base}/observation/ap") is not None)

        bluetooth = json.loads(observer.latest(f"{base}/observation/bt"))
        # The pseudonymised id goes out; the address the node saw does not.
        assert bluetooth["id"] == "id-1" and "AA:BB:CC:DD:EE:FF" not in json.dumps(bluetooth)
        assert json.loads(observer.latest(f"{base}/observation/ap"))["ssid"] == "MyNet"
        assert json.loads(observer.latest(f"{base}/observation/sta"))["mac"] == "11:22:33:44:55:66"
        assert json.loads(observer.latest(f"{base}/telemetry"))["temperatureC"] == 41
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
        assert len(configs) == 5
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
    "archive_bytes": 1000,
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
            stated(await asyncio.to_thread(_retained, broker.port))

            # The broker keeps nothing across a restart, and the next poll is
            # a minute away: what is retained afterwards was stated again on
            # the reconnect.
            await asyncio.to_thread(broker.stop)
            await asyncio.to_thread(_eventually, lambda: not publisher.is_connected)
            await asyncio.to_thread(broker.start)
            await asyncio.to_thread(_eventually, lambda: publisher.is_connected)
            stated(await asyncio.to_thread(_retained, broker.port))
        finally:
            runner.stop()
            await task

    asyncio.run(scenario())


def test_switching_the_receiver_off_withdraws_everything_it_had_retained(broker, tmp_path):
    broker.start()
    with_receiver = _config(broker.port, tmp_path)
    with_receiver.receiver.admin_socket = RECEIVER_SOCKET
    publisher = MqttPublisher(with_receiver)
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    publisher.publish_receiver_available(True)
    publisher.publish_receiver_state({"uploads": 41})
    before = _retained(broker.port)
    publisher.disconnect()
    assert len([topic for topic in before if "/receiver" in topic]) == 10 + 2

    # The same node, started again with the receiver switched off.
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    try:
        after = _retained(broker.port)
    finally:
        publisher.disconnect()
    assert [topic for topic in after if "/receiver" in topic] == []
    # The node's own entities and state are untouched.
    assert len([topic for topic in after if topic.endswith("/config")]) == 5
    assert after[publisher.status_topic] == "online"


def test_a_command_that_is_not_json_is_handed_over_as_bounded_text(broker, tmp_path):
    broker.start()
    publisher = MqttPublisher(_config(broker.port, tmp_path))
    received = []
    publisher.set_command_handler(received.append)
    publisher.connect()
    _eventually(lambda: publisher.is_connected)
    observer = Observer(broker.port)
    try:
        observer.publish(publisher.cmd_topic, '{"command": "ping"}')
        observer.publish(publisher.cmd_topic, "x" * 5000)
        _eventually(lambda: len(received) == 2)
        assert received[0] == {"command": "ping"}
        assert received[1] == {"raw": "x" * 128}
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
