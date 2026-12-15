"""A configuration the bridge cannot use is refused in one line, in words.

The first install of the app on a real Home Assistant stopped with a bare
``FileNotFoundError`` from the TLS library, which names neither the file nor
the option that points at it. These tests pin the replacement: whatever is
wrong with the configuration or the broker certificates, the operator reads one
line that names the setting and the path, and the process exits with
``EX_CONFIG`` and no traceback.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from biscuit_bridge.__main__ import EXIT_CONFIG
from biscuit_bridge.config import ConfigError, load
from biscuit_bridge.mqtt_publisher import MqttPublisher

BRIDGE = Path(__file__).resolve().parents[1]
OPENSSL = shutil.which("openssl")
KEY = "ab" * 32

needs_openssl = pytest.mark.skipif(OPENSSL is None, reason="needs the openssl command")


def _toml(tmp_path: Path, *, mqtt: dict[str, str], top: str = "") -> Path:
    lines = [top, "[mqtt]", 'host = "127.0.0.1"', "tls = true"]
    lines += [f'{name} = "{value}"' for name, value in mqtt.items()]
    lines += ["", "[webui]", "enabled = false", ""]
    path = tmp_path / "bridge.toml"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def _start(config: Path) -> subprocess.CompletedProcess[str]:
    """Start the bridge as the app does. Every case here must stop by itself."""
    env = {"PATH": os.environ["PATH"], "MAC_HASH_KEY": KEY}
    return subprocess.run(
        [sys.executable, "-m", "biscuit_bridge", "--config", str(config)],
        cwd=BRIDGE,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _refused(proc: subprocess.CompletedProcess[str], *expected: str) -> str:
    assert proc.returncode == EXIT_CONFIG, proc.stderr
    assert "Traceback" not in proc.stderr
    errors = [line for line in proc.stderr.splitlines() if " ERROR " in line]
    assert len(errors) == 1, proc.stderr
    assert "configuration error:" in errors[0]
    for text in expected:
        assert text in errors[0], errors[0]
    return errors[0]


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


def _publisher(tmp_path: Path, monkeypatch, **mqtt: str) -> MqttPublisher:
    monkeypatch.setenv("MAC_HASH_KEY", KEY)
    return MqttPublisher(load(str(_toml(tmp_path, mqtt=mqtt))))


# -- what the first install hit ----------------------------------------------


def test_a_missing_ca_certificate_is_named_with_its_setting(tmp_path):
    missing = tmp_path / "mqtt-ca.crt"
    line = _refused(_start(_toml(tmp_path, mqtt={"ca_cert": str(missing)})))
    assert "mqtt.ca_cert" in line and str(missing) in line and "does not exist" in line


def test_a_directory_is_not_taken_for_a_certificate(tmp_path):
    _refused(
        _start(_toml(tmp_path, mqtt={"ca_cert": str(tmp_path)})),
        "mqtt.ca_cert",
        str(tmp_path),
        "is not a file",
    )


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_an_unreadable_ca_certificate_is_named(tmp_path):
    locked = tmp_path / "mqtt-ca.crt"
    locked.write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    locked.chmod(0)
    _refused(
        _start(_toml(tmp_path, mqtt={"ca_cert": str(locked)})),
        "mqtt.ca_cert",
        str(locked),
        "cannot read",
    )


def test_a_file_that_is_not_a_certificate_is_named(tmp_path):
    junk = tmp_path / "mqtt-ca.crt"
    junk.write_text("this is not a certificate\n", encoding="utf-8")
    _refused(
        _start(_toml(tmp_path, mqtt={"ca_cert": str(junk)})),
        "mqtt.ca_cert",
        str(junk),
        "could not be loaded as a PEM CA certificate",
    )


# -- mutual TLS ---------------------------------------------------------------


@pytest.mark.parametrize("only", ["client_cert", "client_key"])
def test_half_a_client_certificate_pair_is_refused_not_ignored(tmp_path, only):
    # Ignoring it left a node that was meant to present a certificate
    # connecting without one.
    ca = tmp_path / "ca.crt"
    ca.write_text("unused: the pair is checked first\n", encoding="utf-8")
    _refused(
        _start(_toml(tmp_path, mqtt={"ca_cert": str(ca), only: str(tmp_path / "node.pem")})),
        "mqtt.client_cert and mqtt.client_key must be set together",
    )


@needs_openssl
@pytest.mark.parametrize("missing", ["client_cert", "client_key"])
def test_a_missing_client_certificate_or_key_is_named(tmp_path, monkeypatch, pki, missing):
    paths = {"client_cert": str(pki["cert"]), "client_key": str(pki["key"])}
    paths[missing] = str(tmp_path / "not-there.pem")
    with pytest.raises(ConfigError) as refused:
        _publisher(tmp_path, monkeypatch, ca_cert=str(pki["ca"]), **paths)
    message = str(refused.value)
    assert f"mqtt.{missing}" in message and paths[missing] in message
    assert "does not exist" in message


@needs_openssl
def test_a_key_that_does_not_match_its_certificate_is_refused_in_words(tmp_path, monkeypatch, pki):
    other = tmp_path / "other.key"
    _openssl("genrsa", "-out", str(other), "2048")
    with pytest.raises(ConfigError) as refused:
        _publisher(
            tmp_path,
            monkeypatch,
            ca_cert=str(pki["ca"]),
            client_cert=str(pki["cert"]),
            client_key=str(other),
        )
    message = str(refused.value)
    assert str(pki["cert"]) in message and str(other) in message
    assert "could not be loaded" in message


@needs_openssl
def test_an_encrypted_key_is_refused_without_asking_for_a_passphrase(tmp_path, pki):
    # OpenSSL would otherwise prompt on a terminal the app does not have.
    locked = tmp_path / "locked.key"
    _openssl(
        "pkey", "-in", str(pki["key"]), "-aes256", "-passout", "pass:secret", "-out", str(locked)
    )
    files = {"ca_cert": str(pki["ca"]), "client_cert": str(pki["cert"]), "client_key": str(locked)}
    config = _toml(tmp_path, mqtt=files)
    line = _refused(_start(config), "mqtt.client_key", str(locked), "could not be loaded")
    assert "secret" not in line


@needs_openssl
def test_usable_certificates_are_accepted(tmp_path, monkeypatch, pki):
    # Building the publisher loads every file; it does not connect.
    _publisher(
        tmp_path,
        monkeypatch,
        ca_cert=str(pki["ca"]),
        client_cert=str(pki["cert"]),
        client_key=str(pki["key"]),
    )


# -- any other refusal --------------------------------------------------------


def test_a_setting_the_loader_refuses_is_one_line_too(tmp_path):
    ca = tmp_path / "ca.crt"
    ca.write_text("unused\n", encoding="utf-8")
    config = _toml(tmp_path, mqtt={"ca_cert": str(ca)}, top='transport = "carrier-pigeon"')
    _refused(_start(config), "transport must be 'ble' or 'uart'")
