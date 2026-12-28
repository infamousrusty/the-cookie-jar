"""The set-up file: what is taken over, what is refused, and that nothing is done by half."""

from __future__ import annotations

import base64
import importlib.util
import stat
import struct
import sys
from pathlib import Path
from types import ModuleType

import pytest

PACKAGE = Path(__file__).parents[2] / "package/root"


def load(name: str) -> ModuleType:
    path = PACKAGE / f"usr/lib/cookie-jar-gateway/{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


set_up = load("set_up")


def key(kind: str = "ssh-ed25519", *fields: bytes) -> str:
    parts = (kind.encode(), *(fields or (b"\x07" * 32,)))
    raw = b"".join(struct.pack(">I", len(part)) + part for part in parts)
    return f"{kind} {base64.b64encode(raw).decode()}"


GOOD = f"""
hostname = "gateway"
timezone = "Europe/London"
ssh_keys = ["{key()} me@desk"]
management = ["192.168.10.0/24", "fd00:10::/64"]
"""


@pytest.fixture
def zones(tmp_path: Path) -> Path:
    folder = tmp_path / "zones"
    (folder / "Europe").mkdir(parents=True)
    (folder / "Europe/London").write_text("TZif")
    return folder


@pytest.fixture
def machine(tmp_path: Path, zones: Path) -> tuple[Path, Path, Path]:
    boot, etc = tmp_path / "boot", tmp_path / "etc"
    boot.mkdir()
    etc.mkdir()
    return boot, etc, zones


def files(folder: Path) -> list[str]:
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if not path.is_dir())


def test_a_good_file_is_taken_over_and_removed(machine: tuple[Path, Path, Path]) -> None:
    boot, etc, zones = machine
    (boot / "setup.toml").write_text(GOOD)
    (boot / "setup-error.txt").write_text("from last time")

    assert set_up.main(boot, etc, zones) == 0

    assert files(boot) == []
    ours = etc / "cookie-jar-gateway"
    assert (ours / "authorized_keys").read_text() == f"{key()} me@desk\n"
    assert (ours / "management.nft").read_text().splitlines()[1:] == [
        "add element inet cookie_jar management4 { 192.168.10.0/24 }",
        "add element inet cookie_jar management6 { fd00:10::/64 }",
    ]
    assert (etc / "hostname").read_text() == "gateway\n"
    assert (etc / "localtime").readlink() == zones / "Europe/London"
    assert files(etc) == [
        "cookie-jar-gateway/authorized_keys",
        "cookie-jar-gateway/management.nft",
        "hostname",
        "localtime",
    ]
    for path in ours.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_a_new_file_replaces_everything_it_names(machine: tuple[Path, Path, Path]) -> None:
    boot, etc, zones = machine
    for network in ("10.0.0.0/24", "10.0.9.0/24"):
        (boot / "setup.toml").write_text(
            f'ssh_keys = ["{key()}"]\nmanagement = ["{network}"]\n', encoding="utf-8-sig"
        )
        assert set_up.main(boot, etc, zones) == 0
    assert "10.0.0.0" not in (etc / "cookie-jar-gateway/management.nft").read_text()
    assert not (etc / "hostname").exists()


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (('hostname = "gateway"', 'hostname = "My Gateway"'), "hostname"),
        (('hostname = "gateway"', 'hostname = "-gateway"'), "hostname"),
        (('hostname = "gateway"', "hostname = 7"), "hostname"),
        (("Europe/London", "Europe/Atlantis"), "timezone"),
        (("Europe/London", "../../../etc/shadow"), "timezone"),
        (("Europe/London", "/etc/shadow"), "timezone"),
        (("hostname", "password"), "unknown setting: password"),
        (("192.168.10.0/24", "0.0.0.0/0"), "too wide"),
        (("192.168.10.0/24", "10.0.0.0/7"), "too wide"),
        (("192.168.10.0/24", "8.0.0.0/8"), "too wide"),
        (("192.168.10.0/24", "224.0.0.0/24"), "too wide"),
        (("fd00:10::/64", "::/0"), "too wide"),
        (("fd00:10::/64", "2001:db8::/32"), "too wide"),
        (("192.168.10.0/24", "192.168.10.5/24"), "host bits"),
        (("192.168.10.0/24", "10.0.0.0/24 }; flush ruleset; {"), "management"),
        (("fd00:10::/64", "fe80::1%eth0"), "leave out %"),
        (("fd00:10::/64", "fe80::1%x }; flush ruleset; #"), "leave out %"),
        (("management = [", 'management = "10.0.0.0/24" #'), "a list"),
        (('"192.168.10.0/24"', "7"), "quotation marks"),
        (("ssh-ed25519", 'command=\\"id\\" ssh-ed25519'), "has to begin with its type"),
        ((key(), "ssh-ed25519 AAAA"), "damaged"),
        *(((key(), key()[: 12 + cut]), "damaged") for cut in (20, 28, 40, 64)),
        ((key(), key("ssh-ed25519", b"\x07" * 32, b"")), "damaged"),
        ((key(), key("ssh-ed25519", b"\x07" * 31)), "damaged"),
        ((key(), key().replace("ssh-ed25519 ", "ssh-rsa ")), "damaged"),
        ((key(), "ssh-dss AAAAB3NzaC1kc3MAAACBAP"), "has to begin with its type"),
        ((key(), key("ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\x07" * 256)), "3072 bits"),
        ((key(), "-----BEGIN OPENSSH PRIVATE KEY-----"), "PRIVATE key"),
        ((GOOD, "ssh_keys = ["), "not valid TOML"),
        ((GOOD, ""), "ssh_keys"),
    ],
)
def test_a_wrong_file_changes_nothing_and_says_why(
    machine: tuple[Path, Path, Path], change: tuple[str, str], words: str
) -> None:
    boot, etc, zones = machine
    assert change[0] in GOOD
    (boot / "setup.toml").write_text(GOOD.replace(*change))

    code = set_up.main(boot, etc, zones)

    assert code == set_up.REFUSED
    assert files(etc) == []
    assert files(boot) == ["setup-error.txt", "setup.toml"]
    assert words in (boot / "setup-error.txt").read_text()


def test_what_is_not_a_small_text_file_is_refused(machine: tuple[Path, Path, Path]) -> None:
    boot, etc, zones = machine
    source = boot / "setup.toml"
    source.write_bytes(b"\xff\xfe" * 10)
    assert set_up.main(boot, etc, zones) == set_up.REFUSED
    source.write_text(GOOD + "#" * 65536)
    assert set_up.main(boot, etc, zones) == set_up.REFUSED
    source.unlink()
    source.symlink_to(zones / "Europe/London")
    assert set_up.main(boot, etc, zones) == set_up.REFUSED
    source.unlink()
    source.mkdir()
    assert set_up.main(boot, etc, zones) == set_up.REFUSED
    assert files(etc) == []


def test_a_comment_cannot_add_a_line_or_an_option() -> None:
    taken = set_up.read_key(f"{key()} me\n{key()} other")
    assert "\n" not in taken
    assert len(taken.split()) == 3


@pytest.mark.parametrize(
    "good",
    [
        key("ssh-rsa", b"\x01\x00\x01", b"\x00" + b"\x07" * 384),
        key("ecdsa-sha2-nistp256", b"nistp256", b"\x04" + b"\x07" * 64),
        key("sk-ssh-ed25519@openssh.com", b"\x07" * 32, b"ssh:"),
    ],
)
def test_other_kinds_of_keys(good: str) -> None:
    assert set_up.read_key(good) == good


@pytest.mark.parametrize("writes", range(3))
def test_a_full_disk_changes_nothing_and_is_a_failure(
    machine: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, writes: int
) -> None:
    boot, etc, zones = machine
    (boot / "setup.toml").write_text(GOOD)
    (etc / "hostname").write_text("before\n")
    done: list[int] = []
    sync = set_up.os.fsync

    def full(handle: int) -> None:
        if len(done) == writes:
            raise OSError(28, "No space left on device")
        done.append(handle)
        sync(handle)

    monkeypatch.setattr(set_up.os, "fsync", full)
    assert set_up.main(boot, etc, zones) == 1
    assert files(etc) == ["hostname"]
    assert (etc / "hostname").read_text() == "before\n"
    assert (boot / "setup.toml").exists()
    assert "No space left" in (boot / "setup-error.txt").read_text()
