"""Broker settings that cannot be used stop the connection, not the bridge.

The first install of the app on a real Home Assistant stopped with a bare
``FileNotFoundError`` from the TLS library, which names neither the file nor
the option that points at it. An exit with a clear line was the first repair.
These tests pin the second: the bridge keeps running, connects to nothing, and
reports a coded set-up finding (what is wrong, naming the setting and the
path, and the one action that fixes it) in the log and through the overview
API its interface reads. A configuration the bridge cannot run with at all is
still refused in one line with ``EX_CONFIG`` and no traceback.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from biscuit_bridge import preflight
from biscuit_bridge.__main__ import EXIT_CONFIG
from biscuit_bridge.config import load
from biscuit_bridge.mqtt_publisher import MqttPublisher

BRIDGE = Path(__file__).resolve().parents[1]
OPENSSL = shutil.which("openssl")
KEY = "ab" * 32

needs_openssl = pytest.mark.skipif(OPENSSL is None, reason="needs the openssl command")


def _toml(tmp_path: Path, *, mqtt: dict[str, object], top: str = "", webui: str = "") -> Path:
    lines = [top, "[mqtt]", 'host = "127.0.0.1"', "tls = true"]
    lines += [f"{name} = {json.dumps(value)}" for name, value in mqtt.items()]
    lines += ["", "[webui]", webui or "enabled = false", ""]
    path = tmp_path / "bridge.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _finding(tmp_path: Path, monkeypatch, top: str = "", **mqtt: object) -> preflight.Finding:
    """The one finding a publisher built from these broker settings holds."""
    monkeypatch.setenv("MAC_HASH_KEY", KEY)
    publisher = MqttPublisher(load(str(_toml(tmp_path, mqtt=mqtt, top=top))))
    assert len(publisher.findings) == 1, publisher.findings
    return publisher.findings[0]


def _openssl(*arguments: str) -> None:
    subprocess.run([OPENSSL, *arguments], check=True, capture_output=True, timeout=60)


@pytest.fixture
def pki(tmp_path):
    """A CA and one client certificate with its key, as files."""
    ca_key, ca = tmp_path / "ca.key", tmp_path / "ca.crt"
    key, request, cert = tmp_path / "node.key", tmp_path / "node.csr", tmp_path / "node.crt"
    _openssl("genrsa", "-out", str(ca_key), "2048")
    _openssl(
        "req", "-x509", "-new", "-key", str(ca_key), "-days", "2", "-subj", "/CN=test-ca",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-out", str(ca),
    )  # fmt: skip
    _openssl("genrsa", "-out", str(key), "2048")
    _openssl("req", "-new", "-key", str(key), "-subj", "/CN=node-01", "-out", str(request))
    _openssl(
        "x509", "-req", "-in", str(request), "-CA", str(ca), "-CAkey", str(ca_key),
        "-CAcreateserial", "-days", "2", "-out", str(cert),
    )  # fmt: skip
    return {"ca": ca, "cert": cert, "key": key}


# -- what the first install hit ----------------------------------------------


def test_a_missing_ca_certificate_is_named_with_its_setting_and_its_fix(tmp_path, monkeypatch):
    missing = tmp_path / "mqtt-ca.crt"
    finding = _finding(tmp_path, monkeypatch, ca_cert=str(missing))
    assert finding.code == preflight.CA_MISSING == "MQTT-03"
    assert finding.problem == f"mqtt.ca_cert is {missing}, which does not exist"
    assert finding.fix == (
        f"Put the CA certificate that signed the broker's certificate at {missing}, "
        "or set mqtt.ca_cert to where it is"
    )


def test_the_add_on_reads_its_own_option_name_and_folder(tmp_path, monkeypatch):
    # The same check, worded for the operator of the add-on: the option is
    # mqtt_ca_cert there, and certificates live in Home Assistant's /ssl.
    finding = _finding(tmp_path, monkeypatch, top="addon = true", ca_cert="/ssl/mqtt-ca.crt")
    assert finding.code == "MQTT-03"
    assert finding.problem == "mqtt_ca_cert is /ssl/mqtt-ca.crt, which does not exist"
    assert finding.fix == (
        "Put the CA certificate that signed the broker's certificate at /ssl/mqtt-ca.crt, "
        "or set mqtt_ca_cert to where it is (the app reads certificates from Home "
        "Assistant's /ssl folder)"
    )
    assert "mqtt.ca_cert" not in finding.line()


def test_no_ca_certificate_at_all_is_a_finding_not_an_unverified_connection(tmp_path, monkeypatch):
    finding = _finding(tmp_path, monkeypatch)
    assert finding.code == "MQTT-03"
    assert "mqtt.ca_cert is not set" in finding.problem and "verified TLS" in finding.problem
    assert finding.fix.startswith("Set mqtt.ca_cert to the PEM file of the CA certificate")


def test_a_directory_is_not_taken_for_a_certificate(tmp_path, monkeypatch):
    finding = _finding(tmp_path, monkeypatch, ca_cert=str(tmp_path))
    assert finding.code == "MQTT-03"
    assert finding.problem == f"mqtt.ca_cert is {tmp_path}, which is not a file"
    # Not "put the certificate at <that directory>".
    assert finding.fix.startswith("Set mqtt.ca_cert to a file the bridge can read")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_an_unreadable_ca_certificate_is_named(tmp_path, monkeypatch):
    locked = tmp_path / "mqtt-ca.crt"
    locked.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    locked.chmod(0)
    finding = _finding(tmp_path, monkeypatch, ca_cert=str(locked))
    assert finding.code == "MQTT-03"
    assert finding.problem == f"mqtt.ca_cert is {locked}, which cannot be read by this process"


def test_a_file_that_is_not_a_certificate_is_named(tmp_path, monkeypatch):
    junk = tmp_path / "mqtt-ca.crt"
    junk.write_text("this is not a certificate\n", encoding="utf-8")
    finding = _finding(tmp_path, monkeypatch, ca_cert=str(junk))
    assert finding.code == preflight.CA_NOT_A_CERTIFICATE == "MQTT-04"
    assert f"mqtt.ca_cert is {junk}" in finding.problem
    assert "could not be loaded as a PEM CA certificate" in finding.problem


def test_turning_verification_off_is_a_finding_and_nothing_connects(tmp_path, monkeypatch):
    ca = tmp_path / "ca.crt"
    ca.write_text("unused: the switch is checked first\n", encoding="utf-8")
    finding = _finding(tmp_path, monkeypatch, ca_cert=str(ca), tls_insecure=True)
    assert finding.code == preflight.VERIFICATION_DISABLED == "MQTT-08"
    assert "Remove mqtt.tls_insecure" in finding.fix


# -- mutual TLS ---------------------------------------------------------------


@needs_openssl
@pytest.mark.parametrize("only", ["client_cert", "client_key"])
def test_half_a_client_certificate_pair_is_refused_not_ignored(tmp_path, monkeypatch, pki, only):
    # Ignoring it left a node that was meant to present a certificate
    # connecting without one.
    finding = _finding(
        tmp_path, monkeypatch, ca_cert=str(pki["ca"]), **{only: str(tmp_path / "node.pem")}
    )
    assert finding.code == preflight.CLIENT_PAIR_INCOMPLETE == "MQTT-05"
    assert "mqtt.client_cert and mqtt.client_key must be set together" in finding.problem
    assert "clear both" in finding.fix


@needs_openssl
@pytest.mark.parametrize("missing", ["client_cert", "client_key"])
def test_a_missing_client_certificate_or_key_is_named(tmp_path, monkeypatch, pki, missing):
    paths = {"client_cert": str(pki["cert"]), "client_key": str(pki["key"])}
    paths[missing] = str(tmp_path / "not-there.pem")
    finding = _finding(tmp_path, monkeypatch, ca_cert=str(pki["ca"]), **paths)
    assert finding.code == preflight.CLIENT_FILE_MISSING == "MQTT-06"
    assert finding.problem == f"mqtt.{missing} is {paths[missing]}, which does not exist"


@needs_openssl
def test_a_key_that_does_not_match_its_certificate_is_refused_in_words(tmp_path, monkeypatch, pki):
    other = tmp_path / "other.key"
    _openssl("genrsa", "-out", str(other), "2048")
    finding = _finding(
        tmp_path,
        monkeypatch,
        ca_cert=str(pki["ca"]),
        client_cert=str(pki["cert"]),
        client_key=str(other),
    )
    assert finding.code == preflight.CLIENT_PAIR_UNUSABLE == "MQTT-07"
    assert str(pki["cert"]) in finding.problem and str(other) in finding.problem
    assert "could not be loaded" in finding.problem


@needs_openssl
def test_an_encrypted_key_is_refused_without_asking_for_a_passphrase(tmp_path, monkeypatch, pki):
    # OpenSSL would otherwise prompt on a terminal the app does not have.
    locked = tmp_path / "locked.key"
    _openssl(
        "pkey", "-in", str(pki["key"]), "-aes256", "-passout", "pass:secret", "-out", str(locked)
    )
    finding = _finding(
        tmp_path,
        monkeypatch,
        ca_cert=str(pki["ca"]),
        client_cert=str(pki["cert"]),
        client_key=str(locked),
    )
    assert finding.code == "MQTT-07"
    assert str(locked) in finding.problem and "secret" not in finding.line()
    assert "no passphrase on the key" in finding.fix


@needs_openssl
def test_usable_certificates_leave_no_finding(tmp_path, monkeypatch, pki):
    # Building the publisher loads every file; it does not connect.
    monkeypatch.setenv("MAC_HASH_KEY", KEY)
    files = {
        "ca_cert": str(pki["ca"]),
        "client_cert": str(pki["cert"]),
        "client_key": str(pki["key"]),
    }
    assert MqttPublisher(load(str(_toml(tmp_path, mqtt=files)))).findings == ()


def test_a_publisher_with_a_finding_never_touches_the_network(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MAC_HASH_KEY", KEY)
    missing = str(tmp_path / "ca.crt")
    publisher = MqttPublisher(load(str(_toml(tmp_path, mqtt={"ca_cert": missing}))))

    def refuse(*_args, **_kwargs):
        raise AssertionError("the MQTT client must not be started")

    for call in ("connect_async", "connect", "loop_start", "reconnect"):
        monkeypatch.setattr(publisher._client, call, refuse)

    with caplog.at_level("INFO", logger="biscuit_bridge"):
        publisher.connect()
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert errors == [
        f"set-up needed {publisher.findings[0].line()}",
        "not connecting to the MQTT broker until that is resolved; the rest of the bridge "
        "is running",
    ]
    assert not [r for r in caplog.records if "connecting to the MQTT broker at" in r.getMessage()]

    # The bridge carries on publishing into nothing, and stops cleanly.
    for call in ("disconnect", "loop_stop", "publish"):
        monkeypatch.setattr(publisher._client, call, refuse)
    assert publisher.is_connected is False
    publisher.publish_scan_state("idle")
    publisher.disconnect()


# -- the running bridge -------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _overview(port: int, proc: subprocess.Popen[str]) -> dict:
    """The overview the interface reads, once the bridge serves it."""
    # Generous: the image job runs this under an emulated CPU.
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        assert proc.poll() is None, "the bridge stopped instead of staying up"
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/app/api/overview", timeout=2
            ) as resp:
                return json.load(resp)
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            time.sleep(0.2)
    raise AssertionError("the bridge never served its overview")


def test_the_bridge_stays_up_says_what_is_missing_and_connects_to_nothing(tmp_path):
    # The first install, replayed: TLS on, the CA certificate not there yet.
    missing = tmp_path / "mqtt-ca.crt"
    port = _free_port()
    with socket.socket() as broker:
        # Stands where the broker would be. Nothing may connect to it.
        broker.bind(("127.0.0.1", 0))
        broker.listen()
        config = _toml(
            tmp_path,
            # A serial port that does not exist keeps the radio side idle.
            top='transport = "uart"\n\n[serial]\nport = "/dev/does-not-exist"\n',
            mqtt={"port": broker.getsockname()[1], "ca_cert": str(missing)},
            webui=f"enabled = true\nport = {port}",
        )
        proc = subprocess.Popen(
            [sys.executable, "-m", "biscuit_bridge", "--config", str(config)],
            cwd=BRIDGE,
            env={"PATH": os.environ["PATH"], "MAC_HASH_KEY": KEY},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            state = _overview(port, proc)
            # What ingress opens first is "/": it must arrive at the interface
            # that shows these findings, not at a page of its own.
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as resp:
                landing = resp.url
            broker.settimeout(1.0)
            with pytest.raises(TimeoutError):
                broker.accept()
        finally:
            proc.send_signal(signal.SIGTERM)
            _, stderr = proc.communicate(timeout=30)

    assert landing == f"http://127.0.0.1:{port}/app/"
    assert state["mqtt_connected"] is False
    assert state["setup"] == [
        {
            "code": "MQTT-03",
            "problem": f"mqtt.ca_cert is {missing}, which does not exist",
            "fix": f"Put the CA certificate that signed the broker's certificate at {missing}, "
            "or set mqtt.ca_cert to where it is",
            # A setting: corrected by the operator, then a restart.
            "rechecked": False,
        }
    ]
    assert state["connection"] == {"profile": "tls", "tier": "", "shared_account": False}
    assert proc.returncode == 0, stderr
    assert "Traceback" not in stderr
    errors = [line for line in stderr.splitlines() if " ERROR " in line]
    assert len(errors) == 2, stderr
    assert "set-up needed [MQTT-03]" in errors[0] and str(missing) in errors[0]
    assert "not connecting to the MQTT broker" in errors[1]


# -- a configuration the bridge cannot run with at all ------------------------


def test_a_setting_the_loader_refuses_is_one_line_and_an_exit(tmp_path):
    config = _toml(tmp_path, mqtt={}, top='transport = "carrier-pigeon"')
    proc = subprocess.run(
        [sys.executable, "-m", "biscuit_bridge", "--config", str(config)],
        cwd=BRIDGE,
        env={"PATH": os.environ["PATH"], "MAC_HASH_KEY": KEY},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == EXIT_CONFIG, proc.stderr
    assert "Traceback" not in proc.stderr
    errors = [line for line in proc.stderr.splitlines() if " ERROR " in line]
    assert len(errors) == 1, proc.stderr
    assert "configuration error: transport must be 'ble' or 'uart'" in errors[0]
