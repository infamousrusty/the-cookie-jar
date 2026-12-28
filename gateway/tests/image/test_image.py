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
import ssl
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from archive import Archive
from vm import GUEST, HOST, STRANGER, Machine, run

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
    assert "cookie-jar-in: " in log and re.search(r"cookie-jar-out: .* UID=0 ", log)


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
    assert len(units) == 3
    for unit in units:
        machine.root(f"systemd-analyze security --threshold=25 --no-pager {unit}")


def test_only_what_the_preset_names_is_enabled(machine: Machine) -> None:
    text = machine.root("cat /usr/lib/systemd/system-preset/50-cookie-jar-gateway.preset")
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


# Updates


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
    (package,) = machine.image.parent.glob("cookie-jar-gateway-os_*.deb")
    machine.send(package, "/var/tmp/new.deb")
    machine.root("systemctl disable cookie-jar-gateway-setup.service")
    machine.root("dpkg --install /var/tmp/new.deb && rm /var/tmp/new.deb", timeout=300)
    for unit in ("setup", "firewall"):
        machine.root(f"systemctl is-enabled cookie-jar-gateway-{unit}.service")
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


def test_without_its_firewall_it_stays_off_the_network(machine: Machine) -> None:
    """Such a start does not count as good either, so a new kernel would be given up."""
    machine.root("echo 'this is no rule' > /etc/cookie-jar-gateway/management.nft")
    machine.root('kernel-install add "$(uname -r)" "/boot/vmlinuz-$(uname -r)"')
    assert "+3.conf" in machine.root(f"ls {ENTRIES}")
    machine.happened("RESET")  # forget the ones from before
    machine.root("rm -f /efi/cookie-jar/setup.toml; sync; systemctl --no-block reboot")
    machine.wait_for_event("RESET", 120)
    leases = machine.folder / "leases"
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
