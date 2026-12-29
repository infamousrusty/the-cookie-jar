"""The script that makes the certificate, on a machine that is not one: it writes to folders
of this test. It needs root for the owner of the key, as it does in real life."""

from __future__ import annotations

import os
import shutil
import ssl
import subprocess
from pathlib import Path

import pytest

SDR = Path(__file__).resolve().parents[1]
AS_ROOT = [] if os.getuid() == 0 else ["sudo", "-n"]
LONG = "a-name-that-is-longer-than-a-subject-can-be." + "radio." * 5 + "home.arpa"
BOTH = "compose.yaml:compose.https.yaml"


def _root(*command) -> subprocess.CompletedProcess[str]:
    return subprocess.run([*AS_ROOT, *map(str, command)], capture_output=True, text=True)


pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None or _root("true").returncode != 0,
    reason="needs openssl and root, or sudo without a question",
)


class Machine:
    """A folder with the scripts, as a copy of the repository has them."""

    def __init__(self, folder):
        self.sdr, self.tls = folder / "sdr", folder / "tls"
        shutil.copytree(SDR / "host", self.sdr / "host")
        self.environment = self.sdr / ".env"

    def run(self, *arguments):
        script = self.sdr / "host" / "certificate.sh"
        return _root("env", f"SDR_TLS_FOLDER={self.tls}", script, *arguments)

    def well(self, *arguments):
        done = self.run(*arguments)
        assert done.returncode == 0, done.stderr
        return done.stdout

    @property
    def settings(self):
        if not self.environment.exists():
            return {}
        return dict(line.split("=", 1) for line in self.environment.read_text().splitlines())

    def shown(self, file, *what):
        """What openssl says about a certificate."""
        command = ("openssl", "x509", "-in", self.tls / file, "-noout", *what)
        done = _root(*command)
        assert done.returncode == 0, done.stderr
        return done.stdout


@pytest.fixture
def machine(tmp_path):
    one = Machine(tmp_path)
    yield one
    _root("rm", "-rf", one.tls, one.sdr)


def _signed(folder, authority, name, days=10):
    """A certificate for this name from that authority, as a person may have one."""
    key, file = folder / f"{name}.key", folder / f"{name}.pem"
    command = [
        *("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"),
        *("-noenc", "-days", str(days), "-keyout", str(key), "-out", str(file)),
        *("-subj", f"/CN={name}"),
    ]
    if authority is None:
        command += ["-addext", "basicConstraints=critical,CA:TRUE"]
        command += ["-addext", "keyUsage=critical,keyCertSign"]
    else:
        command += ["-CA", str(authority[0]), "-CAkey", str(authority[1])]
        command += ["-addext", "basicConstraints=critical,CA:FALSE"]
        command += ["-addext", f"subjectAltName=DNS:{name}"]
    subprocess.run(command, check=True, capture_output=True)
    return file, key


@pytest.mark.parametrize(
    ("site", "named", "limited"),
    [
        ("radio.home.arpa", "DNS:radio.home.arpa", "DNS:radio.home.arpa"),
        ("192.0.2.10", "IP Address:192.0.2.10", "IP:192.0.2.10/255.255.255.255"),
        (LONG, f"DNS:{LONG}", f"DNS:{LONG}"),
    ],
)
def test_a_certificate_of_an_authority_that_can_sign_nothing_more(machine, site, named, limited):
    machine.environment.write_text("SDR_PORT=8500\n")
    said = machine.well(site)
    assert machine.settings == {
        "SDR_PORT": "8500",
        "SDR_SITE": site,
        "SDR_TLS_DIR": str(machine.tls),
        "SDR_AUTHORITY": "own",
        "COMPOSE_FILE": BOTH,
    }
    # The key is for the web server alone, and that of the authority is nowhere.
    assert {str(one.relative_to(machine.tls)) for one in machine.tls.rglob("*.pem")} == {
        "certificate.pem",
        "key.pem",
        "authority/ca.pem",
    }
    assert not [one for one in machine.tls.rglob("*") if "authority.key" in one.name]
    key = (machine.tls / "key.pem").stat()
    assert (key.st_uid, key.st_gid, key.st_mode & 0o777) == (7100, 7100, 0o400)

    assert named in machine.shown("certificate.pem", "-ext", "subjectAltName")
    assert "TLS Web Server Authentication" in machine.shown(
        "certificate.pem", "-ext", "extendedKeyUsage"
    )
    assert "CA:TRUE, pathlen:0" in machine.shown("authority/ca.pem", "-ext", "basicConstraints")
    assert limited in machine.shown("authority/ca.pem", "-ext", "nameConstraints")
    fingerprint = machine.shown("authority/ca.pem", "-fingerprint", "-sha256").split("=")[1]
    assert fingerprint.strip() in said
    ssl.create_default_context(cafile=machine.tls / "authority" / "ca.pem")

    before = (machine.tls / "certificate.pem").read_text()
    machine.well(site)
    assert (machine.tls / "certificate.pem").read_text() != before
    assert machine.settings["COMPOSE_FILE"] == BOTH

    machine.well("--remove")
    assert machine.settings == {"SDR_PORT": "8500"}
    assert not machine.tls.exists()


def test_a_certificate_that_somebody_has(machine, tmp_path):
    authority = _signed(tmp_path, None, "authority")
    mine = _signed(tmp_path, authority, "radio.example")
    other = _signed(tmp_path, authority, "other.example")
    stranger = _signed(tmp_path, None, "stranger")
    machine.environment.write_text("COMPOSE_FILE=compose.yaml:compose.mqtt.yaml\n")

    for arguments, why in (
        (("radio.example", mine[0], other[1]), "does not belong"),
        (("radio.example", *other), "is not for radio.example"),
        (("radio.example", *mine, stranger[0]), "not from this authority"),
        (("radio.example", tmp_path / "none", mine[1]), "cannot read"),
    ):
        refused = machine.run(*arguments)
        assert refused.returncode == 1
        assert why in refused.stderr
    assert not machine.tls.exists()

    machine.well("radio.example", *mine)
    assert machine.settings == {
        "SDR_SITE": "radio.example",
        "SDR_TLS_DIR": str(machine.tls),
        "COMPOSE_FILE": "compose.yaml:compose.mqtt.yaml:compose.https.yaml",
    }
    assert not (machine.tls / "authority" / "ca.pem").exists()
    machine.well("radio.example", *mine, authority[0])
    assert machine.settings["SDR_AUTHORITY"] == "own"
    machine.well("--remove")
    assert machine.settings == {"COMPOSE_FILE": "compose.yaml:compose.mqtt.yaml"}


@pytest.mark.parametrize(
    "site",
    [
        *(
            "300.1.1.1",
            "localhost",
            "https://radio.home.arpa",
            "radio.home.arpa:443",
            "a b",
            "*.home.arpa",
        ),
        *("", "x\nSDR_PORT=1", "radio..arpa", "-radio", "1.2.3", "{$HOME}"),
    ],
)
def test_what_is_no_name_changes_nothing(machine, site):
    refused = machine.run(site)
    assert refused.returncode == 1
    assert machine.settings == {}
    assert not machine.tls.exists()


@pytest.mark.parametrize("site", ["radio.home.arpa", "192.0.2.10"])
def test_with_its_key_the_authority_could_sign_for_this_place_alone(tmp_path, site):
    """Nobody has the key. But whoever trusts the authority need not rely on that."""
    script = (SDR / "host" / "certificate.sh").read_text(encoding="utf-8")
    assert script.count('  rm "${2:?}/authority.key"\n') == 1
    kept = script.replace('  rm "${2:?}/authority.key"\n', f'  cp "$2/authority.key" {tmp_path}/\n')
    (tmp_path / "host").mkdir()
    shutil.copy(SDR / "host" / "settings.sh", tmp_path / "host")
    (tmp_path / "host" / "certificate.sh").write_text(kept, encoding="utf-8")
    tls = tmp_path / "tls"
    made = _root("env", f"SDR_TLS_FOLDER={tls}", "bash", tmp_path / "host/certificate.sh", site)
    assert made.returncode == 0, made.stderr
    _root("chmod", "644", tmp_path / "authority.key")
    authority = tls / "authority" / "ca.pem"

    def accepted(name: str) -> bool:
        leaf = tmp_path / "leaf.pem"
        command = [
            *("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"),
            *("-noenc", "-days", "9", "-keyout", "/dev/null", "-out", str(leaf)),
            *("-subj", "/CN=web", "-CA", str(authority), "-CAkey", str(tmp_path / "authority.key")),
            *("-addext", "basicConstraints=critical,CA:FALSE"),
            *("-addext", f"subjectAltName={name}"),
        ]
        subprocess.run(command, check=True, capture_output=True)
        checked = subprocess.run(
            ["openssl", "verify", "-x509_strict", "-CAfile", str(authority), str(leaf)],
            capture_output=True,
            text=True,
        )
        assert (
            checked.returncode == 0
            or "permitted subtree" in checked.stderr
            or ("excluded subtree" in checked.stderr)
        )
        return checked.returncode == 0

    foreign = ["DNS:www.bank.example", "DNS:home.arpa", "IP:192.0.2.1", "IP:2001:db8::1"]
    names = ["DNS:radio.home.arpa", "IP:192.0.2.10", *foreign]
    try:
        assert [name for name in names if accepted(name)] == [
            f"{'IP' if site[0].isdigit() else 'DNS'}:{site}"
        ]
    finally:
        _root("rm", "-rf", tls, tmp_path / "authority.key", tmp_path / ".env")


def test_a_key_in_the_file_of_the_certificate_stays_secret(machine, tmp_path):
    authority = _signed(tmp_path, None, "authority")
    mine = _signed(tmp_path, authority, "radio.example")
    both, whole = tmp_path / "both.pem", tmp_path / "whole.pem"
    both.write_text(mine[1].read_text() + mine[0].read_text())
    whole.write_text(authority[0].read_text() + authority[1].read_text())
    machine.well("radio.example", both, both, whole)
    for file in ("certificate.pem", "authority/ca.pem"):
        assert "BEGIN CERTIFICATE" in (machine.tls / file).read_text()
        assert "PRIVATE" not in (machine.tls / file).read_text()


@pytest.mark.parametrize(
    "line", ['"compose.yaml:compose.mqtt.yaml"', "compose.yaml:compose.mqtt.yaml # a broker"]
)
def test_a_line_that_cannot_be_added_to_is_named_and_nothing_changes(machine, line):
    machine.environment.write_text(f"COMPOSE_FILE={line}\n")
    for arguments in (("radio.home.arpa",), ("--remove",)):
        refused = machine.run(*arguments)
        assert refused.returncode == 1
        assert "COMPOSE_FILE" in refused.stderr
    assert machine.environment.read_text() == f"COMPOSE_FILE={line}\n"
    assert not machine.tls.exists()
