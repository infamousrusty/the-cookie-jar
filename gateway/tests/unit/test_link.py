"""Joining the app: what the firewall lets through, and what is left after a failure."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

GATEWAY = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(GATEWAY / "package/link/usr/lib/cookie-jar-link"))

import link  # noqa: E402


@pytest.mark.parametrize(
    ("host", "to"),
    [
        ("192.168.1.10", "ip daddr 192.168.1.10 "),
        ("fd00::10", "ip6 daddr fd00::10 "),
        ("home-assistant.lan", ""),
    ],
)
def test_the_firewall_opens_for_one_user_and_one_port(host: str, to: str) -> None:
    line = link.rule(host, "8444").splitlines()[1]
    assert line == (
        "add rule inet cookie_jar services_out"
        f' meta skuid "cookie-jar-link" {to}tcp dport 8444 accept'
    )


@pytest.mark.parametrize(
    ("host", "port"),
    [
        ("192.168.1.10", "0"),
        ("192.168.1.10", "65536"),
        ("192.168.1.10", "1-65535"),
        ("192.168.1.10", ""),
        ("", "8444"),
        ("a b", "8444"),
        ("x\nflush ruleset", "8444"),
        ("fe80::1%eth0; accept", "8444"),
        ("-x", "8444"),
    ],
)
def test_nothing_else_gets_into_the_rule(host: str, port: str) -> None:
    with pytest.raises(link.Refused):
        link.rule(host, port)


class Machine:
    """The gateway with a program that answers as it is told."""

    def __init__(self, folder: Path) -> None:
        self.key, self.way = folder / "node.json", folder / "link.nft"
        self.joins: list[int] = []
        self.did: list[str] = []

    def sdrctl(self, action: str, *, text: str) -> subprocess.CompletedProcess[str]:
        self.did.append(action)
        if action == "invitation":
            return subprocess.CompletedProcess([], 0, "10.0.0.2 8444\n", "")
        assert "10.0.0.2" in self.way.read_text()  # before that nothing gets out
        if (code := self.joins.pop(0)) == 0:
            self.key.touch()
        return subprocess.CompletedProcess([], code, "", "sdrctl: the reason\n" if code else "")


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    it = Machine(tmp_path)
    monkeypatch.setattr(link, "KEY", it.key)
    monkeypatch.setattr(link, "RULE", it.way)
    monkeypatch.setattr(link, "WAIT_S", 0)
    monkeypatch.setattr(link, "sdrctl", it.sdrctl)
    monkeypatch.setattr(link, "systemctl", lambda *what: it.did.append(" ".join(what)))
    return it


RELOAD = "reload cookie-jar-gateway-firewall.service"


def test_it_joins_when_the_app_is_a_little_late(machine: Machine) -> None:
    machine.joins = [link.LATER, link.LATER, 0]
    assert "10.0.0.2, port 8444" in link.join("text")
    assert machine.did == [
        "invitation",
        RELOAD,
        *("join", "join", "join"),
        "restart cookie-jar-link.service",
    ]
    with pytest.raises(link.Refused, match="joined already"):
        link.join("text")


@pytest.mark.parametrize("answers", [[1], [link.LATER] * link.TRIES])
def test_a_failure_leaves_no_way_open(machine: Machine, answers: list[int]) -> None:
    machine.joins = list(answers)
    with pytest.raises(link.Refused, match="the reason"):
        link.join("text")
    assert machine.joins == [] and not machine.way.exists()
    assert machine.did[-1] == RELOAD


def test_after_parting_nothing_is_left(machine: Machine) -> None:
    machine.joins = [0]
    link.join("text")
    link.leave()
    assert not machine.key.exists() and not machine.way.exists()
    assert machine.did[-2:] == ["stop cookie-jar-link.service", RELOAD]


@pytest.mark.parametrize(
    ("url", "says"),
    [
        ("https://10.0.0.2:8444", "10.0.0.2 8444"),
        ("https://[fd00::2]:8444", "fd00::2 8444"),
        ("https://home.lan", "home.lan 443"),
    ],
)
def test_the_radio_platform_still_answers_like_this(url: str, says: str) -> None:
    holds = {"url": url, "authority": "x", "pinned": True, "code": "cje_x"}
    text = "cookie-jar-sdr." + base64.urlsafe_b64encode(json.dumps(holds).encode()).decode()
    done = subprocess.run(
        [sys.executable, "-B", "-m", "cookie_jar_sdr.sdrctl", "invitation"],
        input=text.rstrip("=") + "\n",
        capture_output=True,
        text=True,
        check=True,
        cwd=GATEWAY.parent / "sdr",
    )
    assert done.stdout.strip() == says
    link.rule(*done.stdout.split())
