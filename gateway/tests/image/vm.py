"""The gateway image in a virtual machine, on a network that ends in this process.

Everything runs in a network namespace of its own (see ``run.sh``), so the machine under
test reaches this process and nothing else, and no rule or address of the host changes.
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import socket
import subprocess
import threading
import time
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

WRITER: Final = Path(__file__).parents[2] / "write-image.sh"
FIRMWARE: Final = Path("/usr/share/OVMF")
TAP: Final = "gw0"
MAC: Final = "52:54:00:c0:0c:1e"
#: The network of the machine. ``HOST`` is where its owner works; ``STRANGER`` is a second
#: address of this process, on the same wire but outside the management networks.
HOST: Final = "10.77.0.1"
STRANGER: Final = "10.77.1.1"
GUEST: Final = "10.77.0.2"
#: The start partition begins at the first megabyte of the image.
ESP_OFFSET: Final = 1024 * 1024
#: The system's own partition comes after the start partition of one gigabyte.
ROOT_OFFSET: Final = 1025 * 1024 * 1024


def run(*command: str | Path, timeout: float = 60, **options: Any) -> str:
    done = subprocess.run(
        [str(part) for part in command],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=timeout,
        **options,
    )
    return done.stdout


def make_network(folder: Path) -> subprocess.Popen[bytes]:
    """The wire, two addresses on it, and a DHCP and DNS server."""
    run("ip", "link", "set", "lo", "up")
    run("ip", "tuntap", "add", TAP, "mode", "tap")
    for address in (f"{HOST}/16", f"{STRANGER}/16"):
        run("ip", "address", "add", address, "dev", TAP)
    run("ip", "link", "set", TAP, "up")
    return subprocess.Popen(
        [
            "dnsmasq",
            "--keep-in-foreground",
            "--conf-file=/dev/null",
            "--user=root",
            f"--interface={TAP}",
            "--bind-interfaces",
            f"--dhcp-range={GUEST},{GUEST},255.255.0.0,1h",
            f"--dhcp-host={MAC},{GUEST}",
            f"--dhcp-leasefile={folder / 'leases'}",
            "--no-resolv",
            "--no-hosts",
            f"--address=/deb.debian.org/{HOST}",
            f"--address=/debian.pool.ntp.org/{HOST}",
        ]
    )


@contextmanager
def loop_device(file: Path) -> Iterator[str]:
    """The file as a disk."""
    device = run("losetup", "--find", "--show", file).strip()
    try:
        yield device
    finally:
        run("losetup", "--detach", device)


@dataclass
class Machine:
    #: As it is downloaded: packed, with the checksum beside it.
    image: Path
    folder: Path
    disk_size: str = "8G"
    #: What the disk and the network card are: a PC's, or those of a virtual machine.
    drive: str = "nvme,serial=gateway"
    card: str = "e1000e"
    #: Made with ``write-image.sh`` as the disk file of a virtual machine.
    virtual: bool = False
    process: subprocess.Popen[bytes] | None = None
    _control: socket.socket | None = field(default=None, repr=False)
    _events: list[str] = field(default_factory=list, repr=False)
    #: How often the machine has reset itself since its power came on.
    _resets: int = field(default=0, repr=False)
    _one_at_a_time: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self.disk = self.folder / "disk.raw"
        shutil.copyfile(FIRMWARE / "OVMF_VARS_4M.ms.fd", self.folder / "vars.fd")
        self.key = self.folder / "key"
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "owner", "-f", self.key)
        settings = self.folder / "setup.toml"
        settings.write_text(self.settings())
        self.kind = "raw"
        if self.virtual:
            self.kind, self.disk = "qcow2", self.folder / "disk.qcow2"
            run(WRITER, self.image, self.disk, settings, timeout=300)
            return
        run("truncate", "--size", self.disk_size, self.disk)
        with loop_device(self.disk) as device:
            run(WRITER, self.image, device, settings, input=f"{device}\n", timeout=300)

    # The start partition, as its owner sees it on another computer

    @property
    def _esp(self) -> str:
        return f"{self.disk}@@{ESP_OFFSET}"

    def put(self, name: str, text: str) -> None:
        source = self.folder / "put"
        source.write_text(text, encoding="utf-8")
        subprocess.run(["mmd", "-D", "s", "-i", self._esp, "::/cookie-jar"], check=False, stderr=-3)
        run("mcopy", "-o", "-i", self._esp, source, f"::/cookie-jar/{name}")

    def listed(self, folder: str) -> list[str]:
        return run("mdir", "-b", "-i", self._esp, f"::{folder}").splitlines()

    def settings(self, **changes: str) -> str:
        values = {
            "hostname": '"gateway-under-test"',
            "timezone": '"Europe/London"',
            "ssh_keys": f'["{self.key.with_suffix(".pub").read_text().strip()}"]',
            "management": f'["{HOST}/32"]',
        } | changes
        return "".join(f"{name} = {text}\n" for name, text in values.items())

    def set_up(self, **changes: str) -> None:
        self.put("setup.toml", self.settings(**changes))

    # Power

    def start(self) -> None:
        (self.folder / "monitor").unlink(missing_ok=True)
        started_before = self._firmware_starts()
        fast = os.access("/dev/kvm", os.R_OK | os.W_OK)
        self.process = subprocess.Popen(
            [
                "qemu-system-x86_64",
                *("-machine", "q35,smm=on"),
                *("-accel", "kvm" if fast else "tcg,thread=multi"),
                *("-cpu", "host" if fast else "max"),
                *("-smp", "2" if fast else "4"),
                *("-m", "2048"),
                "-nodefaults",
                *("-display", "none"),
                *("-vga", "std"),
                *("-global", "driver=cfi.pflash01,property=secure,value=on"),
                *(
                    "-drive",
                    f"if=pflash,format=raw,unit=0,readonly=on,file={FIRMWARE}/OVMF_CODE_4M.ms.fd",
                ),
                *("-drive", f"if=pflash,format=raw,unit=1,file={self.folder}/vars.fd"),
                # At a place of its own, so that it moves none of the others.
                *("-device", "virtio-scsi-pci,id=scsi,addr=0x10"),
                *("-drive", f"if=none,id=disk,format={self.kind},discard=unmap,file={self.disk}"),
                *("-device", f"{self.drive},drive=disk,bootindex=1"),
                *("-netdev", f"tap,id=net,ifname={TAP},script=no,downscript=no"),
                *("-device", f"{self.card},netdev=net,mac={MAC}"),
                *("-device", "qemu-xhci,id=usb"),
                *("-device", "i6300esb"),
                *("-chardev", f"file,id=serial,path={self.folder}/serial.log,append=on"),
                *("-serial", "chardev:serial"),
                *("-qmp", f"unix:{self.folder}/monitor,server=on,wait=off"),
            ],
            stderr=(self.folder / "qemu.log").open("ab"),
        )
        deadline = time.monotonic() + 20
        while not (self.folder / "monitor").exists():
            if time.monotonic() > deadline or self.process.poll() is not None:
                raise RuntimeError("QEMU did not start")
            time.sleep(0.1)
        self._control = socket.socket(socket.AF_UNIX)
        self._control.settimeout(30)
        self._control.connect(str(self.folder / "monitor"))
        self._lines = self._control.makefile("r", encoding="utf-8")
        self._lines.readline()
        self._resets = 0
        self.monitor("qmp_capabilities")
        threading.Thread(
            target=self._help_the_firmware,
            args=(self.process, 60 if fast else 180, started_before),
            daemon=True,
        ).start()

    def _firmware_starts(self) -> int:
        """How often the firmware has said that it hands over to a start program."""
        log = self.folder / "serial.log"
        return log.read_bytes().count(b"BdsDxe: starting Boot") if log.exists() else 0

    def _help_the_firmware(
        self, process: subprocess.Popen[bytes], patience: float, before: int
    ) -> None:
        """Press reset when the firmware of the virtual machine does not get to the disk.

        On GitHub's machines, which are virtual themselves, 13 of 144 cold starts did not get
        there. Four ended in "No bootable option", with an NVMe disk, and the same disk
        started after a reset each time. Nine ended in nothing at all, eight of them with a
        SATA disk. Later one machine reset itself twice within its first start, and the
        firmware was silent after that. This is before the first byte of the image runs, and
        an image that has no start program still fails, because this gives up.
        """
        log, presses, resets = self.folder / "serial.log", 0, 0
        starts, wanted = before, before + 1
        said_no = 0
        deadline = time.monotonic() + patience
        while process.poll() is None and self.process is process:
            time.sleep(0.25)
            try:
                self.monitor("query-status")  # which also reads what has happened
            except (RuntimeError, OSError, AssertionError, ValueError):
                return  # its power is off
            if self._resets != resets:
                resets, wanted = self._resets, starts + 1
                deadline = time.monotonic() + patience
            starts = self._firmware_starts()
            if starts >= wanted:
                presses = 0
                continue
            refusals = log.read_bytes().count(b"No bootable option") if log.exists() else 0
            if presses < 3 and (refusals > said_no or time.monotonic() > deadline):
                said_no, presses, wanted = refusals, presses + 1, starts + 1
                deadline = time.monotonic() + patience
                warnings.warn(
                    f"the firmware did not start, reset pressed; so far: {self._history()}",
                    stacklevel=1,
                )
                with contextlib.suppress(RuntimeError, OSError, AssertionError, ValueError):
                    self.monitor("system_reset")

    def _history(self) -> str:
        """What QEMU has told, such as each reset and whether the watchdog bit."""
        told = self.folder / "events.log"
        return "; ".join(told.read_text().splitlines()[-20:]) if told.exists() else "nothing"

    def monitor(self, command: str, **arguments: Any) -> Any:
        with self._one_at_a_time:
            return self._monitor(command, arguments)

    def _monitor(self, command: str, arguments: dict[str, Any]) -> Any:
        assert self._control and self.process
        if (code := self.process.poll()) is not None:
            raise RuntimeError(f"QEMU has ended with {code}")
        self._control.sendall(json.dumps({"execute": command, "arguments": arguments}).encode())
        while True:
            answer = json.loads(self._lines.readline())
            if "event" in answer:
                moment, name = answer["timestamp"]["seconds"], answer["event"]
                about = json.dumps(answer.get("data", {}))
                with (self.folder / "events.log").open("a") as told:
                    told.write(f"{time.strftime('%H:%M:%S', time.gmtime(moment))} {name} {about}\n")
                # Not those that did not come from the machine itself.
                if answer.get("data", {}).get("guest", True):
                    self._events.append(name)
                    self._resets += name == "RESET"
            if "return" in answer:
                return answer["return"]
            if "error" in answer:
                raise RuntimeError(answer["error"]["desc"])

    def happened(self, name: str) -> bool:
        """Whether this happened since the last time that it was asked for, such as ``RESET``."""
        self.monitor("query-status")
        found = name in self._events
        self._events.clear()
        return found

    def wait_for_event(self, name: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while not self.happened(name):
            if time.monotonic() > deadline:
                raise TimeoutError(f"no {name} after {timeout:.0f} s; see {self.screen(name)}")
            time.sleep(0.5)

    def screen(self, name: str) -> Path:
        target = self.folder / f"{name}.png"
        self.monitor("screendump", filename=str(target), format="png")
        return target

    def disconnect(self) -> None:
        with self._one_at_a_time:
            if self._control:
                self._lines.close()
                self._control.close()
                self._control = None

    def cut_power(self) -> None:
        self.disconnect()
        if self.process:
            self.process.kill()
            self.process.wait()
            self.process = None

    def on_disk(self) -> str:
        """What the firmware finds, beside what the image holds, and the room that is left."""
        image = self.folder / "image.raw"
        run("zstd", "--quiet", "--force", "--decompress", self.image, "-o", image, timeout=300)
        said = [run("df", "--human-readable", self.folder)]
        for file in (image, self.disk):
            for command in (
                ("fdisk", "--list", file),
                ("mdir", "-/", "-b", "-i", f"{file}@@{ESP_OFFSET}", "::"),
                ("cmp", image, self.disk),
            ):
                done = subprocess.run(
                    [str(part) for part in command], capture_output=True, text=True, timeout=120
                )
                said.append(
                    f"{command[0]} {file.name}: {done.returncode}\n{done.stdout}{done.stderr}"
                )
        return "\n".join(said)

    def journal(self) -> str:
        """What the machine wrote down. From its disk, and without power, if nobody gets in."""
        done = self.ssh("sudo journalctl --no-pager --boot all", check=False)
        if done.returncode == 0:
            return done.stdout
        self.cut_power()
        found = self.folder / "journal"
        found.mkdir(exist_ok=True)
        disk = f"{self.disk}?offset={ROOT_OFFSET}"
        run("debugfs", "-R", f"rdump /var/log/journal {found}", disk, stderr=subprocess.DEVNULL)
        return run("journalctl", "--no-pager", "--directory", found / "journal")

    def shut_down(self) -> None:
        self.root("systemctl --no-block poweroff")
        assert self.process
        self.process.wait(timeout=120)
        self.cut_power()

    # The network

    def ssh(
        self,
        command: str,
        *,
        user: str = "gateway",
        source: str = HOST,
        key: Path | None = None,
        timeout: float = 90,
        check: bool = True,
        given: Path = Path(os.devnull),
    ) -> subprocess.CompletedProcess[str]:
        with given.open("rb") as stdin:
            done = subprocess.run(
                [
                    *("ssh", "-F", "/dev/null", "-i", str(key or self.key), "-b", source),
                    *("-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "ConnectTimeout=8"),
                    *("-o", f"UserKnownHostsFile={self.folder}/known"),
                    *("-o", "StrictHostKeyChecking=accept-new"),
                    # A machine that restarts does not say goodbye.
                    *("-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3"),
                    *("-o", "LogLevel=ERROR", f"{user}@{GUEST}", command),
                ],
                stdin=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        said = f"{command}: {done.returncode}: {done.stdout[-3000:]}\n{done.stderr}"
        assert not check or done.returncode == 0, said
        return done

    def root(self, command: str, **options: Any) -> str:
        return self.ssh(f"sudo bash -euo pipefail -c {shlex.quote(command)}", **options).stdout

    def send(self, file: Path, target: str) -> None:
        self.root(f"cat > {target}", given=file)

    def has_power(self) -> None:
        """It may switch itself off, and QEMU may fall over. The number tells which."""
        assert self.process
        if (code := self.process.poll()) is not None:
            log = (self.folder / "serial.log").read_text(errors="replace")
            raise AssertionError(f"the machine is off, QEMU has ended with {code}: {log[-600:]!r}")

    def wait_for_ssh(self, timeout: float = 300) -> None:
        deadline, crashes = time.monotonic() + timeout, 0
        while time.monotonic() < deadline:
            code = self.process.poll() if self.process else None
            if code is not None and code < 0 and crashes < 2:
                # A signal ended QEMU, as a crash does. Nothing in an image may be able to do
                # that, and a real machine is switched on again.
                crashes, deadline = crashes + 1, time.monotonic() + timeout
                warnings.warn(f"QEMU crashed with {code}: {self._history()}", stacklevel=2)
                self.cut_power()
                self.start()
            self.has_power()
            if self.ssh("true", check=False).returncode == 0:
                return
            time.sleep(1)
        raise TimeoutError(f"no SSH after {timeout:.0f} s; see {self.screen('no-ssh')}")
