"""What the README promises, checked on a machine that starts from the image.

The tests run in the order of this file on one machine, as an owner would meet it:
set up, used, updated, broken, repaired. Each leaves the machine usable for the next.
"""

from __future__ import annotations

import contextlib
import http.server
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from archive import Archive
from stick import SimulatedStick
from vm import GUEST, HOST, MAC, STRANGER, Machine, run
from way import CODE, KEY, AppGate

ENTRIES = "/efi/loader/entries"


def eventually(what, seconds: float = 30):  # type: ignore[no-untyped-def]
    """The first true answer. Fails with the last one."""
    deadline = time.monotonic() + seconds
    while not (answer := what()):
        assert time.monotonic() < deadline, f"still {answer!r} after {seconds:.0f} s"
        time.sleep(1)
    return answer


# The start


def test_it_starts_with_secure_boot_and_without_a_failed_unit(machine: Machine) -> None:
    assert "SecureBoot enabled" in machine.root("mokutil --sb-state")
    assert "[integrity]" in machine.root("cat /sys/kernel/security/lockdown")
    eventually(lambda: "starting" not in machine.root("systemctl is-system-running || true"), 90)
    assert machine.root("systemctl --failed --plain --no-legend") == ""
    assert machine.root("systemctl is-system-running") == "running\n"


def test_this_start_counts_as_good(machine: Machine) -> None:
    counting = re.compile(r"\+\d+(-\d+)?\.conf")
    eventually(lambda: not counting.search(machine.root(f"ls {ENTRIES}")))
    assert len(machine.root(f"ls {ENTRIES}").split()) == 1


def test_the_disk_is_used_whole_and_the_machine_has_a_name_of_its_own(machine: Machine) -> None:
    size = int(machine.root("findmnt --noheadings --bytes --output SIZE /"))
    assert size > 6 * 1024**3
    assert re.fullmatch(r"[0-9a-f]{32}\n", machine.root("cat /etc/machine-id"))
    assert machine.root("findmnt -no OPTIONS /efi").count("noexec") == 1


def test_the_set_up_file_was_taken_over_and_removed(machine: Machine) -> None:
    assert machine.root("hostname") == "gateway-under-test\n"
    assert machine.root("date +%Z") in {"GMT\n", "BST\n"}
    assert machine.root("ls /efi/cookie-jar") == ""


# Who gets in


def test_only_the_owner_gets_in(machine: Machine, tmp_path: Path) -> None:
    other = tmp_path / "other"
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", other)
    assert machine.ssh("true", key=other, check=False).returncode == 255
    assert machine.ssh("true", user="root", check=False).returncode == 255
    methods = machine.ssh("true", key=other, check=False).stderr
    assert "Permission denied (publickey)" in methods


def test_no_account_has_a_password_and_no_console_asks_for_one(machine: Machine) -> None:
    shadow = machine.root("cut -d: -f1,2 /etc/shadow").splitlines()
    assert [line for line in shadow if not re.fullmatch(r"[^:]+:(\*|!\*?|!!)", line)] == []
    units = machine.root("systemctl list-units --all --plain --no-legend '*getty*'")
    assert "running" not in units


def ports(source: str, wanted: str, *options: str) -> list[str]:
    found = run(
        *("nmap", "-n", "-Pn", "-T4", "--min-rate", "2000", "--max-retries", "2"),
        *("-e", "gw0", "-S", source, "-p", wanted, "-oG", "-", *options, GUEST),
        timeout=240,
    )
    return re.findall(r"(\d+)/open/", found)


def test_the_owner_finds_ssh_and_nothing_else(machine: Machine) -> None:
    assert ports(HOST, "1-65535", "-sS") == ["22"]


@pytest.mark.skipif(
    not Path("/proc/net/if_inet6").exists() and "CI" not in os.environ,
    reason="this computer has no IPv6",
)
def test_nobody_finds_anything_over_ipv6_unless_it_is_named(machine: Machine) -> None:
    """The set-up file of this machine names no IPv6 network, so SSH is closed there."""
    address = machine.root("ip -6 -oneline address show scope link | awk '{print $4}'")
    link = f"{address.split('/')[0]}%gw0"
    found = run("nmap", "-6", "-n", "-Pn", "-T4", "-sS", "-p", "1-1024", "-oG", "-", link)
    assert "Host: fe80:" in found and "/open/" not in found


def test_a_stranger_finds_nothing(machine: Machine) -> None:
    assert ports(STRANGER, "1-65535", "-sS") == []
    udp = (53, 67, 68, 123, 137, 161, 443, 500, 1900, 5353, 5355)
    listed = ",".join(str(port) for port in udp)
    answer = run("nmap", "-n", "-Pn", "-sU", "-e", "gw0", "-S", STRANGER, "-p", listed, "-oG", "-",
                 "--reason", "-v", GUEST, timeout=120)  # fmt: skip
    # No answer at all. Without the firewall they would say that they are closed.
    assert set(re.findall(r"(\d+)/open\|filtered/", answer)) == {str(port) for port in udp}
    assert machine.ssh("true", source=STRANGER, check=False).returncode == 255
    ping = ["ping", "-c", "2", "-W", "1"]
    assert subprocess.run([*ping, "-I", STRANGER, GUEST], stdout=-3).returncode == 1
    assert subprocess.run([*ping, "-I", HOST, GUEST], stdout=-3).returncode == 0


# What gets out


@pytest.mark.parametrize(
    ("user", "allowed"),
    [
        ("_apt", {443}),
        ("systemd-resolve", {53, 853}),
        ("systemd-timesync", set()),
        ("gateway", set()),
        ("cookie-jar-link", set()),  # nobody has joined it yet
        ("root", set()),
    ],
)
def test_each_user_reaches_only_what_it_needs(
    machine: Machine, user: str, allowed: set[int]
) -> None:
    tried = (22, 53, 80, 123, 443, 853, 1883, 8123)
    # Allowed and nobody there is "refused"; stopped by the firewall is "no route".
    script = "; ".join(
        f'echo "{port} $( (exec 3<>/dev/tcp/{HOST}/{port}) 2>&1 | tail -n 1)"' for port in tried
    )
    answer = machine.root(
        f"setpriv --reuid {user} --regid nogroup --clear-groups bash -c '{script}'"
    )
    lines = dict(line.split(" ", 1) for line in answer.splitlines())
    assert len(lines) == len(tried)
    stopped = {int(port) for port, text in lines.items() if "No route to host" in text}
    assert stopped == set(tried) - allowed


def test_what_was_stopped_is_counted_and_logged(machine: Machine) -> None:
    counted = json.loads(machine.root("nft --json list counters table inet cookie_jar"))
    packets = {c["counter"]["name"]: c["counter"]["packets"] for c in counted["nftables"][1:]}
    assert packets["dropped_in"] > 1000 and packets["dropped_out"] > 10
    log = machine.root("journalctl --boot --dmesg --no-pager --output cat")
    # The log takes a few a minute, so whose packets are in it depends on how fast this ran.
    assert "cookie-jar-in: " in log and re.search(r"cookie-jar-out: .* UID=\d+ ", log)


# The machine itself


def test_kernel_settings_are_in_force(machine: Machine) -> None:
    folder = Path(__file__).parents[2] / "package/root/usr/lib/sysctl.d"
    wanted = dict(
        re.split(r"\s*=\s*", line)
        for line in (folder / "60-cookie-jar-gateway.conf").read_text().splitlines()
        if "=" in line and not line.startswith("#")
    )
    found = machine.root(f"sysctl {' '.join(wanted)}").splitlines()
    assert dict(line.split(" = ") for line in found) == wanted


def test_blocked_modules_do_not_load(machine: Machine) -> None:
    folder = Path(__file__).parents[2] / "package/root/usr/lib/modprobe.d"
    text = (folder / "cookie-jar-gateway.conf").read_text()
    names = re.findall(r"^install (\S+)", text, re.MULTILINE)
    loaded = machine.root(f"for m in {' '.join(names)}; do modprobe $m 2>&- && echo $m; done; true")
    assert loaded == ""
    listed = {line.split()[0] for line in machine.root("lsmod").splitlines()}
    assert listed.isdisjoint(names)


def test_every_driver_for_a_network_adapter_on_usb_is_blocked(machine: Machine) -> None:
    folder = "/usr/lib/modules/$(uname -r)/kernel/drivers/net/usb"
    found = machine.root(f"find {folder} -name '*.ko*' -printf '%f\\n'").splitlines()
    modules = {name.split(".")[0].replace("-", "_") for name in found}
    text = machine.root("cat /usr/lib/modprobe.d/cookie-jar-gateway.conf")
    assert len(modules) > 30
    assert modules - set(re.findall(r"^install (\S+)", text, re.MULTILINE)) == set()


def test_our_services_are_well_sandboxed(machine: Machine) -> None:
    units = machine.root("cd /usr/lib/systemd/system; ls cookie-jar-*.service").split()
    assert len(units) == 8
    for unit in units:
        name = unit.replace("@.", "@ttyUSB9.")
        machine.root(f"systemd-analyze security --threshold=25 --no-pager {name}")


def test_only_what_the_preset_names_is_enabled(machine: Machine) -> None:
    text = machine.root("cat /usr/lib/systemd/system-preset/[45]0-cookie-jar-*.preset")
    wanted = set(re.findall(r"^enable (\S+)$", text, re.MULTILINE))
    # systemd-networkd.service brings these two along ("Also=").
    along = {"systemd-networkd.socket", "systemd-network-generator.service"}
    found = machine.root("systemctl list-unit-files --state=enabled --plain --no-legend")
    assert {line.split()[0] for line in found.splitlines()} == wanted | along


def test_nothing_that_the_image_must_not_hold(machine: Machine) -> None:
    script = "command -v docker gcc cc make curl wget nc telnet grub-install || true"
    assert machine.root(script) == ""
    assert machine.root("swapon --noheadings --show=NAME") == "/dev/zram0\n"


# USB


@pytest.fixture(scope="module")
def usb(machine: Machine, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A hub with a serial adapter, a keyboard, a disk and a network adapter in it."""
    folder = tmp_path_factory.mktemp("usb")
    (folder / "disk").write_bytes(bytes(1024 * 1024))
    for name in ("one", "two"):
        file = {"type": "file", "data": {"out": str(folder / name)}}
        machine.monitor("chardev-add", id=name, backend=file)
    disk = {"driver": "file", "filename": str(folder / "disk")}
    machine.monitor("blockdev-add", driver="raw", **{"node-name": "stick"}, file=disk)
    machine.monitor("netdev_add", type="user", id="other", restrict=True)
    for at, (driver, more) in enumerate(
        [
            ("usb-hub", {}),
            ("usb-serial", {"chardev": "one", "serial": "FT0123456"}),
            ("usb-serial", {"chardev": "two", "serial": ""}),
            ("usb-kbd", {}),
            ("usb-storage", {"drive": "stick"}),
            ("usb-net", {"netdev": "other"}),
        ]
    ):
        port = "1" if at == 0 else f"1.{at}"
        machine.monitor("device_add", driver=driver, id=f"usb{at}", bus="usb.0", port=port, **more)
    eventually(lambda: machine.root("cookie-jar-usb list").count("\n") == 6)
    yield folder


def numbers(machine: Machine, words: str) -> list[str]:
    lines = machine.root("cookie-jar-usb list").splitlines()
    return [line.split()[0] for line in lines if words in line]


def test_nothing_that_is_plugged_in_works_by_itself(machine: Machine, usb: Path) -> None:
    listed = machine.root("cookie-jar-usb list")
    assert listed.count("blocked") == 5 and "admitted" not in listed
    assert machine.root("ls /dev | grep -E 'ttyUSB|ttyACM|^sd' || true") == ""
    assert machine.root("ls /sys/class/net").split() == ["enp0s3", "lo"]


@pytest.mark.parametrize("kind", ["keyboard", "disk", "network"])
def test_some_things_are_never_admitted(machine: Machine, usb: Path, kind: str) -> None:
    (number,) = numbers(machine, kind)
    done = machine.ssh(f"sudo cookie-jar-usb admit {number}", check=False)
    assert done.returncode == 1 and kind in done.stderr
    # Not even by a rule that somebody writes by hand.
    rule = "/etc/cookie-jar-gateway/usb.d/90-by-hand.conf"
    machine.root(f"install -m 0600 <(echo allow) {rule}; systemctl restart usbguard")
    try:
        assert "blocked" in next(
            line for line in machine.root("cookie-jar-usb list").splitlines() if kind in line
        )
    finally:
        machine.root(f"rm {rule}; systemctl restart usbguard")


def test_many_changes_in_a_row_do_not_stop_the_guard(machine: Machine) -> None:
    machine.root("for _ in {1..12}; do systemctl restart usbguard; done; cookie-jar-usb list")


def test_a_serial_adapter_is_admitted_and_forgotten(machine: Machine, usb: Path) -> None:
    first, second = numbers(machine, "0403:6001")
    machine.root(f"cookie-jar-usb admit {first}")
    machine.root("timeout 10 bash -c 'until [ -c /dev/ttyUSB0 ]; do sleep 0.2; done'")

    # It stays in use while another one is admitted.
    machine.root("stty -F /dev/ttyUSB0 raw; systemd-run --unit=held sleep infinity </dev/ttyUSB0")
    before = machine.root("cat /sys/bus/usb-serial/devices/ttyUSB0/../../devnum")
    second = numbers(machine, "0403:6001")[1]
    machine.root(f"cookie-jar-usb admit {second}")
    machine.root("timeout 10 bash -c 'until [ -c /dev/ttyUSB1 ]; do sleep 0.2; done'")
    assert machine.root("cat /sys/bus/usb-serial/devices/ttyUSB0/../../devnum") == before
    machine.root("echo hello > /dev/ttyUSB0; systemctl stop held")
    texts = [eventually(lambda: (usb / "one").read_text() + (usb / "two").read_text())]
    assert "hello" in texts[0]

    rules = machine.root("cat /etc/cookie-jar-gateway/usb.d/50-*").splitlines()
    assert len(rules) == 2
    assert sum("via-port" in rule for rule in rules) == 1

    # Another adapter of the same make, in the same socket, is another device.
    machine.monitor("device_del", id="usb1")
    eventually(lambda: len(numbers(machine, "0403:6001")) == 1)
    machine.monitor(
        "device_add", driver="usb-serial", id="usb1", bus="usb.0", port="1.1",
        chardev="one", serial="FT9999999",
    )  # fmt: skip
    eventually(lambda: numbers(machine, "FT9999999"))
    assert "blocked" in machine.root("cookie-jar-usb list | grep FT9999999")

    (admitted,) = numbers(machine, "admitted")
    machine.root(f"cookie-jar-usb forget {admitted}")
    assert numbers(machine, "admitted") == []
    assert machine.root("ls /dev | grep ttyUSB || true") == ""


class SimulatedBoard(threading.Thread):
    """Answers a scan, and writes down whatever it hears."""

    def __init__(self, path: Path) -> None:
        super().__init__(daemon=True)
        self.heard = b""
        self._line = socket.socket(socket.AF_UNIX)
        self._line.connect(str(path))

    def run(self) -> None:
        while data := self._line.recv(4096):
            self.heard += data
            if b"scanall" in data:
                self._line.sendall(b"".join(b"network %d\r\n" % at for at in range(2000)))


class AppEnd:
    """What the app says to the guard and hears from it, through ``app.py`` on the machine."""

    def __init__(self, machine: Machine) -> None:
        self._machine = machine
        machine.send(Path(__file__).with_name("app.py"), "/run/app.py")
        machine.root("systemd-run --quiet --unit=app python3 -B /run/app.py")

    def heard(self) -> list[dict[str, Any]]:
        text = self._machine.root("cat /run/app/log 2>&- || true")
        return [json.loads(line) for line in text.splitlines()]

    def ask(self, **request: Any) -> None:
        self._machine.root(f"echo {shlex.quote(json.dumps(request))} > /run/app/ask")

    def answer(self, **wanted: Any) -> dict[str, Any]:
        def find() -> dict[str, Any] | None:
            return next((m for m in reversed(self.heard()) if wanted.items() <= m.items()), None)

        return cast("dict[str, Any]", eventually(find))

    def devices_after(self, happens: str) -> None:
        """Do it, and wait until the guard offers the device again."""
        before = len(self.heard())
        self._machine.root(happens)
        eventually(lambda: any(m.get("devices") for m in self.heard()[before:]))

    def text(self, stream: int) -> str:
        """What the device said, after a check that nothing is missing."""
        whole = ""
        for piece in self.heard():
            if piece.get("said") == stream:
                assert piece["at"] == len(whole)
                whole += piece["text"]
        return whole


def test_a_board_reaches_the_app_and_the_app_only_what_is_allowed(
    machine: Machine, usb: Path
) -> None:
    # A short path of its own: a Unix socket cannot have a long one.
    with tempfile.TemporaryDirectory(prefix="cj") as name:
        path = Path(name) / "line"
        address = {"type": "unix", "data": {"path": str(path)}}
        line = {"type": "socket", "data": {"addr": address, "server": True, "wait": False}}
        machine.monitor("chardev-add", id="talks", backend=line)
        board = SimulatedBoard(path)
        board.start()
        machine.monitor(
            "device_add", driver="usb-serial", id="usb9", bus="usb.0", port="1.6",
            chardev="talks", serial="BOARD0001",
        )  # fmt: skip
        eventually(lambda: numbers(machine, "BOARD0001"))
        app = AppEnd(machine)
        assert app.answer(type="devices")["devices"] == []
        machine.root(f"cookie-jar-usb admit {numbers(machine, 'BOARD0001')[0]}")

        (device,) = eventually(lambda: app.answer(type="devices")["devices"])
        assert device["vendor"] == "0403" and device["has_serial"] and not device["unlocked"]
        assert "BOARD0001" not in str(app.heard())
        ports = machine.root("ss --listening --tcp --udp --no-header --numeric --process")
        assert "ser2net" not in ports and "python" not in ports

        opens = {"type": "open", "device": device["id"], "stops": ["stopscan"]}
        app.ask(request=1, mode="commands", **opens)
        stream = app.answer(request=1)["stream"]
        app.ask(tell=stream, text="scanall\n")
        eventually(lambda: app.text(stream).endswith("network 1999\r\n"))
        assert app.text(stream).count("\n") == 2000
        app.ask(tell=stream, text="attack -t deauth\n")
        assert app.answer(type="refused")["why"] == "not_on_the_list"
        app.ask(request=2, mode="full", **opens)
        assert app.answer(request=2)["why"] == "not_unlocked"
        app.ask(request=3, type="close", stream=stream)
        app.answer(type="closed")
        assert board.heard == b"scanall\nstopscan\n"

        # Nobody but the guard gets to a device, and the guard cannot unlock one.
        (tty,) = re.findall(r"ttyUSB\d", machine.root("cookie-jar-serial list"))
        for user, does in (
            ("gateway", f"test -r /run/cookie-jar-serial/{tty}/socket"),
            ("cookie-jar-guard", f"touch /run/cookie-jar-serial-unlocked/{device['id']}"),
            ("cookie-jar-guard", f"touch /etc/cookie-jar-serial/trusted/{device['id']}"),
            ("cookie-jar-guard", f"test -r /dev/{tty}"),
        ):
            command = f"setpriv --reuid {user} --regid {user} --init-groups {does}"
            assert machine.ssh(f"sudo {command}", check=False).returncode != 0, command

        # Unlocked at the gateway, and an attack ends with the unlock.
        assert "for 15 more min" in machine.root(f"cookie-jar-serial unlock {tty}")
        app.ask(request=4, mode="full", **opens)
        stream = app.answer(request=4)["stream"]
        app.ask(tell=stream, text="attack -t deauth\n")
        eventually(lambda: board.heard.endswith(b"attack -t deauth\n"))
        machine.root(f"cookie-jar-serial lock {tty}")
        assert board.heard.endswith(b"deauth\n\nstop\nstopscan\n")
        assert app.answer(type="closed", stream=stream)["why"] == "unlock_over"

        # And with everything else that can happen to the gateway in the meantime.
        guard = "cookie-jar-guard.service"
        for request, happens in enumerate(
            (
                f"systemctl kill --signal KILL {guard}",
                f"systemctl kill --signal KILL cookie-jar-serial@{tty}.service",
                # Both at once, as when the machine is switched off.
                f"systemctl stop {guard} cookie-jar-serial@{tty}.service",
            ),
            start=20,
        ):
            machine.root(f"cookie-jar-serial unlock {tty}")
            app.ask(request=request, mode="full", **opens)
            stream = app.answer(request=request)["stream"]
            app.ask(tell=stream, text="attack -t deauth\n")
            eventually(lambda: board.heard.endswith(b"attack -t deauth\n"))
            if "stop" in happens:
                machine.root(happens)
                assert board.heard.endswith(b"deauth\n\nstop\nstopscan\n")
                happens = happens.replace("stop", "start")
            app.devices_after(happens)
            eventually(lambda: tty in machine.root("cookie-jar-serial list"))
            machine.root(f"cookie-jar-serial lock {tty}")
            assert board.heard.endswith(b"deauth\n\nstop\nstopscan\n")
        app.ask(request=30, mode="commands", **opens)
        stream = app.answer(request=30)["stream"]

        # A stop of the service ends a scan, and it comes back by itself.
        app.ask(tell=stream, text="scanall\n")
        eventually(lambda: board.heard.endswith(b"scanall\n"))
        app.devices_after("systemctl restart cookie-jar-guard.service")
        assert board.heard.endswith(b"scanall\nstopscan\n")

        # Pulled out while in use, and plugged in again: the same board.
        app.ask(request=5, mode="listen", **{**opens, "stops": []})
        stream = app.answer(request=5)["stream"]
        machine.monitor("device_del", id="usb9")
        assert app.answer(type="closed", stream=stream)["why"] == "unplugged"
        eventually(lambda: app.answer(type="devices")["devices"] == [])
        assert machine.root("systemctl --failed --plain --no-legend") == ""
        machine.monitor(
            "device_add", driver="usb-serial", id="usb9", bus="usb.0", port="1.7",
            chardev="talks", serial="BOARD0001",
        )  # fmt: skip
        (again,) = eventually(lambda: app.answer(type="devices")["devices"])
        assert again["id"] == device["id"]

        # Blocked in the middle of an attack.
        (tty,) = eventually(lambda: re.findall(r"ttyUSB\d", machine.root("cookie-jar-serial list")))
        machine.root(f"cookie-jar-serial unlock {tty}")
        app.ask(request=40, mode="full", **opens)
        app.ask(tell=app.answer(request=40)["stream"], text="attack -t deauth\n")
        eventually(lambda: board.heard.endswith(b"attack -t deauth\n"))
        machine.root(f"cookie-jar-usb forget {numbers(machine, 'BOARD0001')[0]}")
        assert board.heard.endswith(b"deauth\n\nstop\nstopscan\n")
        eventually(lambda: app.answer(type="devices")["devices"] == [])
        machine.monitor("device_del", id="usb9")
        machine.root("systemctl stop app; rm -r /run/app /run/app.py")


# The way to the app

#: What a service on the gateway does to talk to the app.
CALLS = """
import asyncio, aiohttp
async def main():
    way = aiohttp.UnixConnector("/run/cookie-jar-uplink/node/controller.sock")
    async with aiohttp.ClientSession(connector=way) as http:
        async with http.ws_connect("http://local/node") as socket:
            print((await socket.receive()).data)
asyncio.run(main())
"""


def gate_for(machine: Machine, folder: Path) -> AppGate:
    """An app whose certificate is valid by the clock of the machine, too."""
    gate = AppGate(folder)
    eventually(lambda: float(machine.root("date +%s")) >= gate.valid_from)
    return gate


def test_it_joins_the_app_and_reaches_nothing_else(machine: Machine, tmp_path: Path) -> None:
    def joins(text: str) -> subprocess.CompletedProcess[str]:
        # From standard input, so that the text is in no list of processes.
        file = tmp_path / "text"
        file.write_text(f"{text}\n")
        return machine.ssh("sudo cookie-jar-link join", check=False, given=file)

    def reaches(*ports: int) -> list[int]:
        script = "; ".join(
            f"(exec 3<>/dev/tcp/{HOST}/{port}) 2>&1 | grep -q 'No route' || echo {port}"
            for port in ports
        )
        user = "setpriv --reuid cookie-jar-link --regid cookie-jar-link --clear-groups"
        return [int(port) for port in machine.root(f'{user} bash -c "{script}"').split()]

    gate = gate_for(machine, tmp_path / "app")
    try:
        assert "Not joined" in machine.root("cookie-jar-link status")
        assert joins("cookie-jar-sdr.half").returncode == 1
        assert gate.asked == [] and reaches(443, 8444) == []
        # A code that does not open anything leaves no way behind.
        done = joins(gate.text(code="cje_" + "x" * 43))
        assert done.returncode == 1 and "Refused" in done.stderr
        assert len(gate.asked) == 1 and reaches(443, 8444) == []

        done = joins(gate.text())
        assert done.returncode == 0, done.stderr
        assert gate.asked[-1] == ("/api/v1/node/join", CODE)
        assert reaches(22, 443, 8123, 8444) == [8444]
        assert joins(gate.text()).returncode == 1  # it has joined already
        key = "/var/lib/cookie-jar-link/node.json"
        assert machine.root(f"stat --format '%U %a' {key}").split() == ["cookie-jar-link", "600"]
        assert KEY not in machine.root("journalctl --boot --output cat")

        # A service that calls is passed on with the key, and nobody else is.
        machine.root(f"cat > /run/calls.py <<'END'{CALLS}END")
        machine.root("systemctl is-active cookie-jar-link.service")
        group = machine.root("id --group cookie-jar-link").strip()
        for user, comes_through in (("7103", True), ("cookie-jar-guard", False)):
            who = f"setpriv --reuid {user} --regid {group} --clear-groups"
            command = f"sudo {who} python3 -B /run/calls.py"
            done = machine.ssh(command, check=False)
            assert ("from far away" in done.stdout) == comes_through, done.stderr
        assert ("/api/v1/node", f"Bearer {KEY}") in gate.asked
        # The real guard of the serial devices comes through by itself, and the real signal
        # processing for the radios.
        devices = eventually(lambda: gate.said("serial"))[0]
        assert devices == {"type": "devices", "version": 1, "devices": []}
        assert ("/api/v1/node/serial", f"Bearer {KEY}") in gate.asked
        told = eventually(lambda: gate.last("inventory"))
        assert gate.said("node")[0]["type"] == "hello" and told["radios"] == []
        (driver,) = told["drivers"]
        assert driver["name"] == "rtlsdr" and not driver.get("problem"), driver

        restart(machine)
        # It says what was logged last: that it is ready, or already that the guard has called.
        up = re.compile("ready|is connected")
        eventually(lambda: up.search(machine.root("cookie-jar-link status")), 90)
        assert reaches(443, 8444) == [8444]
        machine.root("cookie-jar-link leave")
        assert reaches(443, 8444) == []
        assert machine.root(f"ls {key} 2>&- || true") == ""
        assert machine.root("systemctl --failed --plain --no-legend") == ""
    finally:
        gate.close()


def test_a_radio_stick_is_used_by_the_app_and_by_nobody_else(
    machine: Machine, tmp_path: Path
) -> None:
    """Admitted, found, opened, tuned, heard and pulled out, all as the app sees it."""
    gate = gate_for(machine, tmp_path / "app")
    radio = {"device_id": "d_" + "0" * 26, "term": 1, "fence": 1}

    def found() -> list[dict[str, Any]]:
        return cast("list[dict[str, Any]]", gate.last("inventory")["radios"])

    def plug_in() -> SimulatedStick:
        stick = SimulatedStick(path, "STICK0001")
        stick.start()
        machine.monitor(
            "device_add", driver="usb-redir", id="usb8", bus="usb.0", port="3", chardev="air"
        )
        eventually(lambda: numbers(machine, "STICK0001"))
        return stick

    with tempfile.TemporaryDirectory(prefix="cj") as name:
        path = Path(name) / "line"
        address = {"type": "unix", "data": {"path": str(path)}}
        line = {"type": "socket", "data": {"addr": address, "server": True, "wait": False}}
        machine.monitor("chardev-add", id="air", backend=line)
        try:
            text = tmp_path / "text"
            text.write_text(f"{gate.text()}\n")
            machine.ssh("sudo cookie-jar-link join", given=text)
            eventually(lambda: gate.last("inventory"))
            stick = plug_in()
            assert found() == []
            assert "blocked" in machine.root("cookie-jar-usb list | grep STICK0001")

            machine.root(f"cookie-jar-usb admit {numbers(machine, 'STICK0001')[0]}")
            (one,) = eventually(found)
            assert one["product"] == "0bda:2838" and one["serial"] == "STICK0001"
            node = machine.root(
                "udevadm info --query name --root --path"
                " $(dirname $(grep -l STICK0001 /sys/bus/usb/devices/*/serial))"
            ).strip()
            assert machine.root(f"stat --format '%U %G %a' {node}") == "root cookie-jar-radio 660\n"
            for user in ("gateway", "cookie-jar-dsp", "cookie-jar-link", "cookie-jar-guard"):
                who = f"setpriv --reuid {user} --regid {user} --init-groups"
                assert machine.ssh(f"sudo {who} test -r {node}", check=False).returncode == 1
            assert "dvb" not in machine.root("lsmod")

            wanted = {
                "v": 1, "device_id": radio["device_id"], "run": 0, "revision": 0,
                "centre_hz": 446_000_000, "sample_rate_sps": 256_000, "automatic_gain": True,
            }  # fmt: skip
            where = f"usb:{one['product']}:{one['serial']}@{one['place']}"
            gate.tell(type="grant", locator=where, driver="rtlsdr", valid_s=300, **radio)
            gate.tell(type="order", order=1, action="open", wanted=wanted, **radio)
            assert not eventually(lambda: gate.last("done")).get("problem")
            assert stick.centre_hz == pytest.approx(446_000_000, abs=100)
            assert stick.rate_sps == pytest.approx(256_000, abs=1)

            def works() -> dict[str, Any] | None:
                report = gate.last("report")
                # The level is what the signal processing adds, so it has had the samples.
                loud = report.get("level_dbfs") is not None
                return report if loud and report["samples"] > 1_000_000 else None

            report = eventually(works)
            assert report["state"] == "running" and report["locked"]
            assert report["level_dbfs"] == pytest.approx(-10, abs=1.5), report

            machine.monitor("device_del", id="usb8")
            eventually(lambda: gate.last("report")["state"] == "recovering")
            eventually(lambda: found() == [])
            gate.tell(type="withdraw", **radio)
            said = machine.root("cookie-jar-debug save; cat /home/gateway/cookie-jar-debug.txt")
            assert "cookie-jar-radio.service: active" in said and "STICK0001" not in said
            assert machine.root("systemctl --failed --plain --no-legend") == ""
        finally:
            machine.ssh("sudo cookie-jar-link leave", check=False)
            gate.close()


# Updates


def test_the_report_for_finding_a_fault_names_nobody(machine: Machine) -> None:
    assert machine.ssh("/usr/sbin/cookie-jar-debug on", check=False).returncode != 0  # without sudo
    machine.root("cookie-jar-debug on --minutes 5")
    guard = "journalctl --boot --unit cookie-jar-guard --output cat"
    eventually(lambda: "detailed messages are on" in machine.root(guard))
    machine.root("cookie-jar-debug save")
    text = machine.ssh("cat cookie-jar-debug.txt").stdout
    assert machine.ssh("stat --format '%U %a' cookie-jar-debug.txt").stdout == "gateway 600\n"
    for part in ("Secure Boot on", "cookie-jar-guard", "detailed messages are on", "counter "):
        assert part in text, text
    known = machine.key.with_suffix(".pub").read_text().split()[1]
    for private in (HOST, STRANGER, GUEST, MAC, "gateway-under-test", "10.77.", known, KEY, CODE):
        assert private not in text
    machine.root("cookie-jar-debug off")
    eventually(lambda: "detailed messages are off" in machine.root(guard))


@pytest.fixture(scope="module")
def archive(machine: Machine, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Archive]:
    """An archive that calls itself Debian's security archive, on the address of the real one."""
    archive = Archive(tmp_path_factory.mktemp("archive"))

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *arguments: Any) -> None:
            super().__init__(*arguments, directory=str(archive.folder))

        def log_message(self, *_: Any) -> None: ...

    class Server(http.server.ThreadingHTTPServer):
        def shutdown_request(self, request: Any) -> None:
            """End the TLS connection as it should be: apt takes anything else for a cut."""
            with contextlib.suppress(OSError):
                request.unwrap()
            super().shutdown_request(request)

    server = Server((HOST, 443), Quiet)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(archive.certificate, archive.certificate_key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    trusted = "/usr/local/share/ca-certificates/test.crt"
    machine.root(
        f"cat > {trusted} <<'END'\n{archive.certificate.read_text()}END\nupdate-ca-certificates"
    )
    machine.root("mkdir /root/sources; mv /etc/apt/sources.list.d/* /root/sources/")
    key = archive.public_key.replace("\n", "\n ").replace("\n \n", "\n .\n").rstrip()
    machine.root(
        "cat > /etc/apt/sources.list.d/test.sources <<'END'\n"
        "Types: deb\nURIs: https://deb.debian.org/\nSuites: trixie-security\nComponents: main\n"
        f"Signed-By:\n {key}\nEND"
    )
    yield archive
    server.shutdown()
    machine.root(
        "rm /etc/apt/sources.list.d/test.sources; mv /root/sources/* /etc/apt/sources.list.d/"
    )


def test_the_archives_of_the_image_are_debians_own(machine: Machine) -> None:
    text = machine.root("cat /etc/apt/sources.list.d/* /etc/apt/sources.list 2>&- || true")
    assert set(re.findall(r"https?://[^\s]+", text)) <= {
        "https://deb.debian.org/debian",
        "https://deb.debian.org/debian-security",
    }
    suites = set(re.findall(r"^Suites: (.*)$", text, re.MULTILINE))
    assert suites == {"trixie trixie-updates", "trixie-security"}
    assert "/usr/share/keyrings/debian-archive-keyring" in text


def test_a_security_update_is_installed_and_asks_for_the_restart_at_night(
    machine: Machine, archive: Archive
) -> None:
    archive.publish("1.0")
    machine.root("apt-get -q update && apt-get -qy install cookie-jar-update-test", timeout=200)
    machine.root("rm -f /run/reboot-required")
    archive.publish("1.1")
    machine.root("systemctl start apt-daily.service", timeout=300)
    machine.root("systemctl start apt-daily-upgrade.service", timeout=300)
    version = machine.root("dpkg-query --show --showformat='${Version}' cookie-jar-update-test")
    assert version == "1.1"
    machine.root("test -e /run/reboot-required")
    planned = machine.root("cat /run/systemd/shutdown/scheduled")
    assert "MODE=reboot" in planned
    at = int(re.search(r"USEC=(\d+)", planned)[1]) // 1_000_000  # type: ignore[index]
    assert machine.root(f"date --date=@{at} +%H:%M") == "04:00\n"
    machine.root("shutdown -c")


def test_an_archive_with_another_key_is_refused(machine: Machine, archive: Archive) -> None:
    archive.publish("6.6", other_key=True)
    said = machine.root(
        "{ apt-get -q update; apt-cache policy cookie-jar-update-test; } 2>&1 || true"
    )
    assert re.search(r"Missing key|NO_PUBKEY", said), said  # and for no other reason
    assert "6.6" not in said


# Faults


def restart(machine: Machine) -> None:
    before = machine.root("cat /proc/sys/kernel/random/boot_id")
    machine.root("systemctl --no-block reboot")

    def back() -> bool:
        machine.has_power()
        found = machine.ssh("cat /proc/sys/kernel/random/boot_id", check=False)
        return found.returncode == 0 and found.stdout != before

    eventually(back, 600)


def test_a_kernel_that_does_not_start_is_given_up_for_the_one_before(machine: Machine) -> None:
    """An empty initramfs: the kernel starts, finds no disk and stops."""
    running = machine.root("uname -r").strip()
    machine.root(
        f"cp /boot/vmlinuz-{running} /boot/vmlinuz-99.0.0-broken;"
        " head -c 1024 /dev/zero > /boot/initrd.img-99.0.0-broken;"
        " kernel-install add 99.0.0-broken /boot/vmlinuz-99.0.0-broken"
    )
    assert "cookie-jar-gateway-99.0.0-broken+3.conf" in machine.root(f"ls {ENTRIES}")
    restart(machine)
    entries = machine.root(f"ls {ENTRIES}").split()
    assert "cookie-jar-gateway-99.0.0-broken+0-3.conf" in entries
    assert f"cookie-jar-gateway-{running}.conf" in entries
    machine.root("kernel-install remove 99.0.0-broken; rm /boot/*99.0.0-broken")


def test_the_packages_can_be_installed_again_and_the_machine_still_starts(
    machine: Machine,
) -> None:
    """What an update of our package, of the boot loader and of the initramfs does."""
    packages = sorted(machine.image.parent.glob("cookie-jar-gateway-*.deb"))
    assert len(packages) == 4
    for package in packages:
        machine.send(package, f"/var/tmp/{package.name}")
    machine.root("systemctl disable cookie-jar-gateway-setup.service")
    # As in the documentation, except that it is the same version here.
    machine.root("apt-get -qy --reinstall install /var/tmp/*.deb", timeout=300)
    machine.root("rm /var/tmp/*.deb")
    for unit in ("gateway-setup", "gateway-firewall", "guard"):
        machine.root(f"systemctl is-enabled cookie-jar-{unit}.service")
    machine.root("dpkg-reconfigure --frontend noninteractive systemd-boot", timeout=300)
    machine.root("update-initramfs -u", timeout=900)
    assert "+3.conf" in machine.root(f"ls {ENTRIES}")
    restart(machine)
    test_it_starts_with_secure_boot_and_without_a_failed_unit(machine)
    test_this_start_counts_as_good(machine)


def test_a_wrong_set_up_file_changes_nothing(machine: Machine) -> None:
    machine.shut_down()
    machine.set_up(management='["0.0.0.0/0"]', hostname='"changed"')
    machine.start()
    machine.wait_for_ssh()
    assert machine.root("hostname") == "gateway-under-test\n"
    assert "too wide" in machine.root("cat /efi/cookie-jar/setup-error.txt")
    assert "too wide" in machine.root("cat /dev/vcs1")  # on the screen as well


def test_without_its_firewall_it_stays_off_the_network(machine: Machine, network: Path) -> None:
    """Such a start does not count as good either, so a new kernel would be given up."""
    machine.root("echo 'this is no rule' > /etc/cookie-jar-gateway/management.nft")
    machine.root('kernel-install add "$(uname -r)" "/boot/vmlinuz-$(uname -r)"')
    assert "+3.conf" in machine.root(f"ls {ENTRIES}")
    machine.happened("RESET")  # forget the ones from before
    machine.root("rm -f /efi/cookie-jar/setup.toml; sync; systemctl --no-block reboot")
    machine.wait_for_event("RESET", 120)
    leases = network / "leases"
    leases.write_text("")
    run("ip", "neighbour", "flush", "dev", "gw0")

    # It starts, waits two minutes in the emergency mode, and starts again.
    begun = time.monotonic()
    answers = 0
    while not machine.happened("RESET"):
        assert time.monotonic() - begun < 400
        ping = ["ping", "-c", "1", "-W", "2", "-I", HOST, GUEST]
        answers += subprocess.run(ping, stdout=-3, stderr=-3).returncode == 0
    assert time.monotonic() - begun > 110
    assert answers == 0
    assert leases.read_text() == ""
    machine.cut_power()
    (entry,) = machine.listed("/loader/entries/")
    assert re.search(r"\+[012]-[123]\.conf$", entry)


def test_a_new_set_up_file_is_the_way_back_in(machine: Machine) -> None:
    machine.set_up(hostname='"repaired"')
    machine.start()
    machine.wait_for_ssh()
    assert machine.root("hostname") == "repaired\n"
    assert machine.root("systemctl --failed --plain --no-legend") == ""
