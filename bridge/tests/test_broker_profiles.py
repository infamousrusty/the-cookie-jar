"""Which broker the bridge will connect to, and what it refuses.

Three ways to a broker exist (ADR-0014): the operator's over verified TLS, the
one the Home Assistant Supervisor announces inside the host, and, for the
standalone bridge only, plain MQTT to this machine. These tests pin the rules
that keep the weaker two from being reached by accident: plain text is derived
from the Supervisor's entry and never configured, the provider is
allow-listed, every address must be inside the host, an upgrade never moves an
install to a weaker tier, and attacks are not taken over MQTT under an account
every app can get.

The Supervisor is a real HTTP server on loopback here, so what is under test
includes what the bridge sends it and what it does with a bad answer. The
connection itself is exercised against a real broker in test_mqtt_broker.py.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import shutil
import socket
import ssl
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from biscuit_bridge import preflight, supervisor
from biscuit_bridge.catalogue import INDEX
from biscuit_bridge.commands import CommandError, plan
from biscuit_bridge.config import BridgeConfig, load
from biscuit_bridge.runner import ATTACK_NOT_OVER_MQTT, FROM_INTERFACE, OVER_MQTT, Runner

OPENSSL = shutil.which("openssl")
TOKEN = "supervisor-token-0123456789abcdef"
SERVICE_PASSWORD = "the-64-character-service-password-the-broker-app-generated-000000"
ENTRY = {
    "addon": "core_mosquitto",
    "host": "core-mosquitto",
    "port": 1883,
    "ssl": False,
    "protocol": "3.1.1",
    "username": "addons",
    "password": SERVICE_PASSWORD,
}


# -- a stand-in Supervisor ------------------------------------------------------


class _Supervisor:
    """A loopback HTTP server that answers like the Supervisor's service API."""

    def __init__(self) -> None:
        self.status = 200
        self.body: bytes = json.dumps({"result": "ok", "data": ENTRY}).encode()
        self.requests: list[tuple[str, str, str | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.requests.append((self.command, self.path, self.headers.get("Authorization")))
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *_args) -> None:  # keep the test output quiet
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def answer(self, data: object, status: int = 200) -> None:
        self.status = status
        self.body = json.dumps(
            {"result": "ok" if status == 200 else "error", "data": data}
        ).encode()

    def read(self) -> supervisor.MqttService:
        here = supervisor.Way(token=TOKEN, host="127.0.0.1", port=self.port)
        return supervisor.mqtt_service(supervisor.Access(here), timeout=5)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def hassio():
    instance = _Supervisor()
    yield instance
    instance.close()


def test_the_announced_broker_is_read_with_the_containers_token(hassio):
    service = hassio.read()
    assert hassio.requests == [("GET", "/services/mqtt", f"Bearer {TOKEN}")]
    assert service == supervisor.MqttService(
        "core_mosquitto", "core-mosquitto", 1883, False, "addons", SERVICE_PASSWORD
    )
    # The password is carried, and is not what the object prints as.
    assert SERVICE_PASSWORD not in repr(service)


def test_the_provider_is_read_under_either_name_the_supervisor_uses(hassio):
    # "addon" on the default API, "app" on the newer one (renamed in 2026.05).
    renamed = {key: value for key, value in ENTRY.items() if key != "addon"}
    hassio.answer({**renamed, "app": "a0d7b954_emqx"})
    assert hassio.read().provider == "a0d7b954_emqx"


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (400, supervisor.NOT_ANNOUNCED),  # "Service not enabled": nobody provides MQTT
        (401, supervisor.FORBIDDEN),
        (403, supervisor.FORBIDDEN),  # the manifest does not declare the service
        (404, supervisor.UNREACHABLE),
        (500, supervisor.UNREACHABLE),
    ],
)
def test_an_answer_that_is_not_an_entry_is_told_apart(hassio, status, reason):
    hassio.answer({}, status)
    with pytest.raises(supervisor.ServiceUnavailable) as refusal:
        hassio.read()
    assert refusal.value.reason == reason


@pytest.mark.parametrize(
    "change",
    [
        {"addon": None},
        {"addon": "Core Mosquitto; rm -rf /"},
        {"host": ""},
        {"host": "core-mosquitto\nMQTT-03 forged line"},
        {"host": 7},
        {"port": "1883"},
        {"port": 0},
        {"port": 70000},
        {"port": True},
        {"ssl": "false"},
        {"password": 12345},
        {"username": None},
    ],
)
def test_an_entry_of_the_wrong_shape_is_refused_whole(hassio, change):
    # The host and the provider end up in log lines and in the interface.
    hassio.answer({**ENTRY, **change})
    with pytest.raises(supervisor.ServiceUnavailable) as refusal:
        hassio.read()
    assert refusal.value.reason == supervisor.MALFORMED
    assert SERVICE_PASSWORD not in str(refusal.value) and TOKEN not in str(refusal.value)


def test_an_answer_that_is_not_json_or_is_too_large_is_refused(hassio):
    hassio.body = b"<html>not the Supervisor</html>"
    with pytest.raises(supervisor.ServiceUnavailable) as refusal:
        hassio.read()
    assert refusal.value.reason == supervisor.MALFORMED

    hassio.answer({**ENTRY, "padding": "x" * (2 * supervisor.MAX_RESPONSE_BYTES)})
    with pytest.raises(supervisor.ServiceUnavailable) as refusal:
        hassio.read()
    assert refusal.value.reason == supervisor.MALFORMED


def test_a_supervisor_that_does_not_answer_is_unreachable_not_a_crash():
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    with pytest.raises(supervisor.ServiceUnavailable) as refusal:
        nobody = supervisor.Way(token=TOKEN, host="127.0.0.1", port=port)
        supervisor.mqtt_service(supervisor.Access(nobody), timeout=2)
    assert refusal.value.reason == supervisor.UNREACHABLE
    assert TOKEN not in str(refusal.value)


# -- which profile the settings select -------------------------------------------


def _cfg(*, addon: bool = True, **mqtt) -> BridgeConfig:
    cfg = BridgeConfig()
    cfg.addon = addon
    cfg.privacy.mac_hash_key = b"k" * 32
    for key, value in mqtt.items():
        setattr(cfg.mqtt, key, value)
    cfg.validate()
    return cfg


def _finding(call) -> preflight.Finding:
    with pytest.raises(preflight.BrokerNotUsable) as refusal:
        call()
    return refusal.value.finding


def test_an_install_that_has_not_chosen_connects_to_nothing(tmp_path):
    # The app's default. No install is put on a profile it did not choose.
    finding = _finding(
        lambda: preflight.static_target(
            _cfg(connection="ask", ca_cert=str(tmp_path / "mqtt-ca.crt"))
        )
    )
    assert finding.code == preflight.NO_PROFILE_CHOSEN == "MQTT-02"
    assert finding.problem.startswith("mqtt_connection is ask")
    assert "Set mqtt_connection to homeassistant" in finding.fix and "or to tls" in finding.fix
    # Choosing means changing an option, so a restart follows.
    assert finding.rechecked is False


def _ca(tmp_path):
    """A CA certificate as a PEM file."""
    if OPENSSL is None:
        pytest.skip("needs the openssl command")
    key, cert = tmp_path / "ca.key", tmp_path / "ca.crt"
    subprocess.run(
        [OPENSSL, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
         "-days", "2", "-subj", "/CN=test-ca", "-out", str(cert)],
        check=True, capture_output=True, timeout=60,
    )  # fmt: skip
    return cert


def test_an_upgrade_does_not_cut_off_an_install_that_already_uses_tls(tmp_path):
    # The option is new, so an install made before it reads "ask". One that
    # has its CA certificate in place keeps verified TLS: the strongest tier,
    # so nothing is weakened and nothing stops working.
    target = preflight.static_target(_cfg(connection="ask", ca_cert=str(_ca(tmp_path))))
    assert target is not None
    assert (target.profile, target.tier) == ("tls", "tls")
    assert target.tls is not None and target.tls.verify_mode is ssl.CERT_REQUIRED
    assert target.tls.check_hostname is True
    assert target.networks == () and target.shared_account is False
    assert "Set mqtt_connection to tls" in target.notes[0]


def test_the_tls_profile_verifies_and_says_when_it_is_mutual(tmp_path):
    target = preflight.static_target(_cfg(connection="tls", ca_cert=str(_ca(tmp_path))))
    assert target is not None and target.tier == "tls" and target.notes == ()
    assert target.tls is not None and target.tls.minimum_version is ssl.TLSVersion.TLSv1_2


def test_the_homeassistant_profile_is_never_decided_from_the_settings():
    # Its broker is whatever the Supervisor announces at each attempt.
    assert preflight.static_target(_cfg(connection="homeassistant")) is None


def test_an_unknown_profile_is_a_setting_the_bridge_cannot_run_with(tmp_path):
    config = tmp_path / "bridge.toml"
    config.write_text('[mqtt]\nconnection = "plain"\n', encoding="utf-8")
    with pytest.raises(ValueError) as refusal:
        load(str(config))
    assert str(refusal.value) == "mqtt.connection must be one of: ask, homeassistant, tls"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_the_standalone_bridge_may_use_plain_mqtt_on_this_machine(host):
    try:
        target = preflight.static_target(_cfg(addon=False, tls=False, host=host, port=1883))
    except preflight.BrokerNotUsable:
        if host == "::1":
            pytest.skip("IPv6 loopback is not available")
        raise
    assert target is not None
    assert (target.profile, target.tier, target.tls) == ("plain", "local", None)
    # Confined to this host on every attempt, so the tier cannot quietly
    # become a network one if the name later resolves elsewhere.
    assert target.networks == preflight.THIS_HOST
    assert "mqtt.tls is false: plain MQTT, not encrypted" in target.notes[0]
    assert "a broker on this host" in target.notes[0]


def _resolving(monkeypatch, *addresses: str) -> None:
    """Make every name resolve to ``addresses``."""

    def getaddrinfo(host, port, *_args, **_kwargs):
        family = {True: preflight.socket.AF_INET6, False: preflight.socket.AF_INET}
        return [(family[":" in a], 1, 6, "", (a, port)) for a in addresses]

    monkeypatch.setattr(preflight.socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize("address", ["172.30.32.5", "172.30.33.200"])
def test_plain_mqtt_to_another_app_on_the_host_is_the_local_tier(monkeypatch, address):
    # The EMQX app, say: it does not announce itself to the Supervisor, so the
    # homeassistant profile cannot find it, but it is on the host's network.
    _resolving(monkeypatch, address)
    target = preflight.static_target(
        _cfg(connection="tls", tls=False, host="a0d7b954-emqx", port=1883, password="pw")
    )
    assert target is not None
    assert (target.profile, target.tier, target.tls) == ("plain", "local", None)
    assert target.networks == preflight.THIS_HOST
    assert (target.username, target.password) == ("biscuit-node", "pw")
    assert target.notes[0].startswith(
        "mqtt_plain_text is true: plain MQTT, not encrypted, to a0d7b954-emqx:1883, "
        "a broker on this host"
    )


@pytest.mark.parametrize(
    "address", ["192.168.1.20", "10.0.0.5", "172.16.4.4", "169.254.1.1", "fd12::5", "fe80::1"]
)
def test_plain_mqtt_to_a_broker_on_the_local_network_is_the_plain_tier(monkeypatch, address):
    _resolving(monkeypatch, address)
    cfg = _cfg(connection="tls", tls=False, host="broker.lan", port=1883)
    target = preflight.static_target(cfg)
    assert target is not None
    assert (target.profile, target.tier, target.tls) == ("plain", "plain", None)
    assert target.networks == preflight.THIS_HOST + preflight.LOCAL_NETWORK
    note = target.notes[0]
    assert "a broker on the local network" in note
    assert "cross the network unencrypted" in note and "scanning commands" in note


def test_plain_mqtt_counts_as_a_choice_while_the_profile_is_ask(monkeypatch):
    # Switching TLS off is an explicit act; it is not asked about again.
    _resolving(monkeypatch, "192.168.1.20")
    cfg = _cfg(connection="ask", tls=False, host="broker.lan", port=1883)
    target = preflight.static_target(cfg)
    assert target is not None and target.tier == "plain"


@pytest.mark.parametrize(
    ("addon", "switch", "connection"),
    [
        (True, "mqtt_plain_text is true", "mqtt_connection"),
        (False, "mqtt.tls is false", "mqtt.connection"),
    ],
)
def test_plain_mqtt_with_the_homeassistant_profile_is_a_conflict(addon, switch, connection):
    # The announced broker, or the operator's own without TLS: neither is
    # picked for them, and the plain switch is not silently ignored.
    finding = _finding(
        lambda: preflight.static_target(_cfg(addon=addon, connection="homeassistant", tls=False))
    )
    assert finding.code == preflight.PLAIN_WITH_ANNOUNCED == "MQTT-12"
    assert finding.problem.startswith(f"{connection} is homeassistant")
    assert switch in finding.problem
    assert f"set {connection} to tls" in finding.fix
    assert finding.rechecked is False


def test_the_homeassistant_profile_with_tls_left_on_reads_the_announced_broker():
    assert preflight.static_target(_cfg(connection="homeassistant")) is None


@pytest.mark.parametrize(
    "addresses",
    [
        ("192.0.2.10",),  # documentation range: not a local network
        ("8.8.8.8",),
        ("100.64.0.1",),  # the provider's shared space (RFC 6598)
        ("2001:db8::1",),
        ("192.168.1.20", "8.8.8.8"),  # one address outside is enough
    ],
)
def test_plain_mqtt_to_a_broker_on_the_internet_is_a_finding(monkeypatch, addresses):
    # The owner's decision of 2026-12-16: this host and the local network only.
    _resolving(monkeypatch, *addresses)
    finding = _finding(
        lambda: preflight.static_target(
            _cfg(connection="tls", tls=False, host="broker.example", port=1883)
        )
    )
    assert finding.code == preflight.PLAINTEXT_NOT_LOCAL == "MQTT-09"
    assert finding.problem.startswith(
        "mqtt_plain_text is true and mqtt_host is not on this host or the local network"
    )
    assert "plain MQTT is accepted only for a broker on a private" in finding.problem
    assert "set mqtt_plain_text to false" in finding.fix
    assert finding.rechecked is False


def test_a_name_that_does_not_resolve_is_a_finding_for_plain_mqtt():
    finding = _finding(
        lambda: preflight.static_target(
            _cfg(addon=False, tls=False, host="no-such-host.invalid", port=1883)
        )
    )
    assert finding.code == "MQTT-09"
    assert "no-such-host.invalid could not be resolved" in finding.problem
    assert "set mqtt.tls to true" in finding.fix


# -- the announced broker ----------------------------------------------------------


def _announced(cfg: BridgeConfig, entry: dict | Exception = ENTRY) -> preflight.Target:
    def service() -> supervisor.MqttService:
        if isinstance(entry, Exception):
            raise entry
        return supervisor._parse(dict(entry))

    return preflight.announced_target(cfg, service)


def test_everything_about_the_plain_connection_comes_from_the_supervisor():
    # mqtt_host and mqtt_port are the operator's, for the tls profile. Here
    # they are ignored, so plain text cannot be pointed at another machine.
    cfg = _cfg(connection="homeassistant", host="broker.example.org", port=8883)
    target = _announced(cfg)
    assert (target.host, target.port) == ("core-mosquitto", 1883)
    assert (target.username, target.password) == ("addons", SERVICE_PASSWORD)
    assert (target.profile, target.tier, target.tls) == ("homeassistant", "local", None)
    assert target.networks == (ipaddress.ip_network("172.30.32.0/23"),)
    assert target.shared_account is True and target.provider == "core_mosquitto"
    # Said at every start, and never with the password.
    assert "plain MQTT to core-mosquitto:1883" in target.notes[0]
    assert "not protected from other apps on this host" in target.notes[0]
    assert SERVICE_PASSWORD not in repr(target) + "".join(target.notes)


def test_a_login_made_for_the_node_is_used_instead_of_the_shared_account():
    cfg = _cfg(connection="homeassistant", username="biscuit-node-01", password="its-own")
    target = _announced(cfg)
    assert (target.username, target.password) == ("biscuit-node-01", "its-own")
    assert target.shared_account is False
    assert "with its own account" in target.notes[0]


def test_a_broker_announced_by_another_app_is_refused_by_name():
    # The first app to register wins, so the entry proves nothing by itself.
    cfg = _cfg(connection="homeassistant")
    finding = _finding(lambda: _announced(cfg, {**ENTRY, "addon": "a0d7b954_emqx"}))
    assert finding.code == preflight.PROVIDER_NOT_ACCEPTED == "MQTT-11"
    assert "announced by the app a0d7b954_emqx" in finding.problem
    assert "mqtt_service_provider accepts core_mosquitto only" in finding.problem
    assert "Set mqtt_service_provider to a0d7b954_emqx" in finding.fix


def test_naming_a_provider_accepts_that_one_and_no_longer_the_default():
    cfg = _cfg(connection="homeassistant", service_provider="a0d7b954_emqx")
    assert _announced(cfg, {**ENTRY, "addon": "a0d7b954_emqx"}).provider == "a0d7b954_emqx"
    assert _finding(lambda: _announced(cfg)).code == "MQTT-11"


def test_no_announced_broker_is_a_finding_that_clears_by_itself():
    cfg = _cfg(connection="homeassistant")
    finding = _finding(
        lambda: _announced(cfg, supervisor.ServiceUnavailable(supervisor.NOT_ANNOUNCED))
    )
    assert finding.code == preflight.NO_BROKER_ANNOUNCED == "MQTT-01"
    assert "Install and start the Mosquitto broker app" in finding.fix
    # A broker that never announces itself (EMQX) has a route in the fix.
    assert "such as EMQX" in finding.fix and "set mqtt_connection to tls" in finding.fix
    assert "mqtt_plain_text" in finding.fix
    # The broker app removes its entry while it is stopped: looked at again
    # on every attempt, no restart of this app needed.
    assert finding.rechecked is True


def test_the_profile_outside_home_assistant_says_so():
    cfg = _cfg(addon=False, connection="homeassistant")
    finding = _finding(
        lambda: _announced(cfg, supervisor.ServiceUnavailable(supervisor.NO_SUPERVISOR))
    )
    assert finding.code == preflight.SERVICE_UNREADABLE == "MQTT-10"
    assert "only works in the Home Assistant app" in finding.problem
    assert finding.fix.startswith("Set mqtt.connection to tls") and finding.rechecked is False


def test_an_app_that_the_supervisor_gave_no_way_is_to_be_updated():
    """Not to set up TLS: that would not bring its Biscuits back."""
    cfg = _cfg(addon=True, connection="homeassistant")
    finding = _finding(
        lambda: _announced(cfg, supervisor.ServiceUnavailable(supervisor.NO_SUPERVISOR))
    )
    assert finding.code == "MQTT-10" and finding.fix.startswith("Update the app: ")
    assert "gave this app no way to reach it" in finding.problem
    (host,) = preflight.cut_off(cfg, ())
    assert (host.code, host.fix) == ("HOST-03", finding.fix)
    assert preflight.cut_off(cfg, (supervisor.Way(socket="/run/s"),)) == ()
    assert preflight.cut_off(_cfg(addon=False), ()) == ()


@pytest.mark.parametrize(
    ("reason", "said"),
    [
        (supervisor.FORBIDDEN, "the Supervisor refused to show it (HTTP 403)"),
        (supervisor.MALFORMED, "it is not a usable entry (HTTP 403)"),
        (supervisor.UNREACHABLE, "the Supervisor did not answer (HTTP 403)"),
    ],
)
def test_an_entry_that_cannot_be_read_is_reported_and_tried_again(reason, said):
    cfg = _cfg(connection="homeassistant")
    finding = _finding(lambda: _announced(cfg, supervisor.ServiceUnavailable(reason, "HTTP 403")))
    assert finding.code == "MQTT-10" and said in finding.problem
    assert finding.rechecked is True


def test_a_broker_announced_with_tls_is_verified_like_any_other():
    target = _announced(_cfg(connection="homeassistant"), {**ENTRY, "ssl": True, "port": 8883})
    assert target.tier == "tls" and target.tls is not None
    assert target.tls.verify_mode is ssl.CERT_REQUIRED and target.tls.check_hostname is True
    # Still confined to the host, and nothing to warn about.
    assert target.networks == preflight.HOST_INTERNAL_NETWORK and target.notes == ()


def test_a_ca_file_that_is_no_certificate_is_a_finding_for_an_announced_tls_broker(tmp_path):
    # Reached on a connection attempt, so it must be a finding the operator
    # can act on, not an error that only the retry log shows.
    not_a_ca = tmp_path / "ca.crt"
    not_a_ca.write_text("not a certificate\n", encoding="utf-8")
    cfg = _cfg(connection="homeassistant", ca_cert=str(not_a_ca))
    finding = _finding(lambda: _announced(cfg, {**ENTRY, "ssl": True, "port": 8883}))
    assert finding.code == "MQTT-04" and finding.rechecked is False
    assert str(not_a_ca) in finding.problem and "mqtt_ca_cert" in finding.fix

    # A path with nothing at it is not the operator's CA: the system's
    # trusted CAs are used, as for any broker announced with TLS.
    cfg = _cfg(connection="homeassistant", ca_cert=str(tmp_path / "absent.crt"))
    assert _announced(cfg, {**ENTRY, "ssl": True, "port": 8883}).tls is not None


# -- the address check -----------------------------------------------------------


def _resolves_to(monkeypatch, *addresses: str) -> None:
    def getaddrinfo(host, port, *_args, **_kwargs):
        return [
            (
                socket.AF_INET6 if ":" in address else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (address, port),
            )
            for address in addresses
        ]

    monkeypatch.setattr(preflight.socket, "getaddrinfo", getaddrinfo)


INSIDE = preflight.HOST_INTERNAL_NETWORK


def test_a_name_that_resolves_inside_the_host_gives_the_addresses_to_use(monkeypatch):
    _resolves_to(monkeypatch, "172.30.33.4", "172.30.33.4", "172.30.32.1")
    # A host-network broker app is at the gateway address, which is inside.
    assert preflight.resolve_within("core-mosquitto", 1883, INSIDE) == [
        "172.30.33.4",
        "172.30.32.1",
    ]


@pytest.mark.parametrize(
    "addresses",
    [
        ("192.168.1.20",),  # a machine on the local network
        ("172.30.34.1",),  # one past the end of the /23
        ("172.30.33.4", "203.0.113.9"),  # one inside, one outside: not inside
        ("::ffff:192.168.1.20",),  # an IPv4 address dressed as IPv6
        ("fd00::1",),
        (),
    ],
)
def test_a_name_with_any_address_outside_the_host_is_refused(monkeypatch, addresses):
    _resolves_to(monkeypatch, *addresses)
    with pytest.raises(preflight.AddressNotAllowed) as refusal:
        preflight.resolve_within("core-mosquitto", 1883, INSIDE)
    assert "outside 172.30.32.0/23" in str(refusal.value)
    assert "sending no credential" in str(refusal.value)


def test_an_ipv4_mapped_address_inside_the_host_is_inside(monkeypatch):
    _resolves_to(monkeypatch, "::ffff:172.30.33.4")
    assert preflight.resolve_within("core-mosquitto", 1883, INSIDE) == ["::ffff:172.30.33.4"]


# -- attack commands over MQTT: refused on every profile ---------------------------


class _Publisher:
    """What the runner asks of the publisher here, and a record of replies."""

    def __init__(self, profile: str, shared_account: bool) -> None:
        self.profile = profile
        self.shared_account = shared_account
        self.results: list[dict] = []

    def publish_command_result(self, result: dict) -> None:
        self.results.append(result)

    def __getattr__(self, name):
        return lambda *_args, **_kwargs: None


def _runner(
    tmp_path, *, shared_account: bool, profile: str = "homeassistant"
) -> tuple[Runner, _Publisher]:
    cfg = BridgeConfig()
    cfg.attacks.enabled = True
    cfg.attacks.audit_log = str(tmp_path / "audit.jsonl")
    cfg.legal.require_acceptance = False
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    publisher = _Publisher(profile, shared_account)
    return Runner(cfg, publisher), publisher  # type: ignore[arg-type]


ATTACK = {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"}


def test_an_attack_sent_over_mqtt_under_the_shared_account_is_refused_and_audited(tmp_path):
    # Every app on the host, and anyone with a Home Assistant login, can
    # publish to the command topic of a stock broker. The confirmation in the
    # payload proves nothing about who sent it.
    runner, _ = _runner(tmp_path, shared_account=True)
    with pytest.raises(CommandError) as refusal:
        asyncio.run(runner._execute(dict(ATTACK), OVER_MQTT))
    assert str(refusal.value) == ATTACK_NOT_OVER_MQTT == "attack_not_accepted_over_mqtt"
    record = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert record["command"] == "atk_rickroll" and record["class"] == "attack"
    assert (record["event"], record["detail"]) == ("refused", ATTACK_NOT_OVER_MQTT)


@pytest.mark.parametrize("command", [" run", "RUN ", "\trun\n", "Run"])
@pytest.mark.parametrize("key", ["atk_rickroll", " atk_rickroll "])
def test_the_gate_reads_a_command_exactly_as_the_planner_does(tmp_path, command, key):
    # The planner strips and lower-cases the command name. A gate that did
    # not would call a padded "run" something else, let it through, and the
    # planner would then run it as the attack it is.
    payload = {"command": command, "key": key, "confirm": "atk_rickroll"}
    planned = plan(dict(payload), attacks_enabled=True, terms_accepted=True)
    assert planned.is_attack and planned.command == "atk_rickroll"

    runner, _ = _runner(tmp_path, shared_account=True)
    with pytest.raises(CommandError) as refusal:
        asyncio.run(runner._execute(dict(payload), OVER_MQTT))
    assert str(refusal.value) == ATTACK_NOT_OVER_MQTT
    record = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert record["command"] == "atk_rickroll" and record["detail"] == ATTACK_NOT_OVER_MQTT


def test_every_attack_in_the_catalogue_is_refused_over_mqtt_under_the_shared_account(tmp_path):
    runner, _ = _runner(tmp_path, shared_account=True)
    attacks = [spec.key for spec in INDEX.values() if spec.attack]
    assert attacks, "the catalogue has attack entries"
    for key in attacks:
        with pytest.raises(CommandError) as refusal:
            asyncio.run(runner._execute({"command": "run", "key": key, "confirm": key}, OVER_MQTT))
        assert str(refusal.value) == ATTACK_NOT_OVER_MQTT, key


def test_the_same_attack_from_the_interface_passes_this_gate(tmp_path):
    # Ingress authenticated whoever pressed the button. It goes on to the
    # usual gates and stops, here, at there being no device connected.
    runner, _ = _runner(tmp_path, shared_account=True)
    with pytest.raises(CommandError) as refusal:
        asyncio.run(runner._execute(dict(ATTACK), FROM_INTERFACE))
    assert str(refusal.value) == "not_connected"


def test_an_attack_over_mqtt_is_refused_on_the_announced_broker_with_the_nodes_own_login_too(
    tmp_path,
):
    # A login of its own does not make the sender known: the Mosquitto app
    # answers every login as a superuser, so no access list keeps others off
    # the command topic (measured in scripts/addon_smoke.sh, section 7).
    runner, _ = _runner(tmp_path, shared_account=False)
    with pytest.raises(CommandError) as refusal:
        asyncio.run(runner._execute(dict(ATTACK), OVER_MQTT))
    assert str(refusal.value) == ATTACK_NOT_OVER_MQTT
    record = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert (record["event"], record["detail"]) == ("refused", ATTACK_NOT_OVER_MQTT)


@pytest.mark.parametrize("profile", ["tls", "ask"])
def test_an_attack_over_mqtt_is_refused_on_the_operators_own_broker_too(tmp_path, profile):
    # The owner's decision of 2026-12-15: refused over MQTT on every profile.
    # The bridge cannot check what a broker allows, and the Mosquitto app's
    # TLS listener applies no access list either. `ask` with a CA
    # certificate in place connects as `tls` (the upgrade path).
    runner, _ = _runner(tmp_path, shared_account=False, profile=profile)
    with pytest.raises(CommandError) as refusal:
        asyncio.run(runner._execute(dict(ATTACK), OVER_MQTT))
    assert str(refusal.value) == ATTACK_NOT_OVER_MQTT
    record = json.loads((tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert (record["event"], record["detail"]) == ("refused", ATTACK_NOT_OVER_MQTT)


@pytest.mark.parametrize("profile", ["tls", "homeassistant"])
def test_scanning_over_mqtt_is_accepted_on_every_profile(tmp_path, profile):
    runner, _ = _runner(tmp_path, shared_account=False, profile=profile)
    with pytest.raises(CommandError) as refusal:
        asyncio.run(runner._execute({"command": "run", "key": "scan_ap"}, OVER_MQTT))
    assert str(refusal.value) == "not_connected"


def test_scanning_over_mqtt_is_not_affected_by_the_shared_account(tmp_path):
    runner, _ = _runner(tmp_path, shared_account=True)
    with pytest.raises(CommandError) as refusal:
        asyncio.run(runner._execute({"command": "run", "key": "scan_ap"}, OVER_MQTT))
    assert str(refusal.value) == "not_connected"


def test_a_command_arriving_from_the_broker_is_marked_as_such(tmp_path):
    # The whole path: the publisher's callback, the queue, the refusal, and
    # the answer that goes back on the result topic.
    runner, publisher = _runner(tmp_path, shared_account=True)

    async def scenario() -> None:
        task = asyncio.create_task(runner.run())
        await asyncio.sleep(0.05)
        runner.enqueue_threadsafe(dict(ATTACK))
        for _ in range(100):
            if publisher.results:
                break
            await asyncio.sleep(0.02)
        runner.stop()
        await task

    runner.cfg.transport = "uart"  # no BLE adapter is involved
    asyncio.run(scenario())
    assert publisher.results and publisher.results[-1]["ok"] is False
    assert publisher.results[-1]["error"] == ATTACK_NOT_OVER_MQTT
