#!/usr/bin/python3 -I
"""Find out why the gateway does not do what it should.

Switches detailed messages on for an hour at most, and writes a file with them and with how
things stand. The file has no key, no address, no name of a network or machine and no serial
number in it, so that it can be passed on.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import re
import shutil
import subprocess  # nosec B404
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Final

#: In memory, so a restart ends it. The guard looks here once a second.
UNTIL: Final = Path("/run/cookie-jar-debug/until")
LONGEST_MINUTES: Final = 60
SAVED: Final = Path("/home/gateway/cookie-jar-debug.txt")
JOINED: Final = Path("/var/lib/cookie-jar-link/node.json")
USB: Final = Path("/sys/bus/usb/devices")
NETWORK: Final = Path("/sys/class/net")
SECURE_BOOT: Final = Path(
    "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
)
MOST_BYTES: Final = 5_000_000

UNITS: Final = (
    "cookie-jar-gateway-setup",
    "cookie-jar-gateway-firewall",
    "cookie-jar-gateway-hostkey",
    "cookie-jar-link",
    "cookie-jar-guard",
    "cookie-jar-serial@*",
    "cookie-jar-radio",
    "cookie-jar-dsp",
)
#: Others that have to run. Their own messages hold addresses, names and serial numbers.
OTHERS: Final = ("usbguard", "ssh", "systemd-networkd", "systemd-resolved", "systemd-timesyncd")
PACKAGES: Final = (
    "cookie-jar-gateway-os",
    "cookie-jar-gateway-serial",
    "cookie-jar-gateway-link",
    "cookie-jar-gateway-radio",
    "ser2net",
    "usbguard",
    "systemd",
    "python3-aiohttp",
    "python3-numpy",
    "libusb-1.0-0",
)
#: What the kernel says about USB and serial devices, and about memory. Nothing else of it.
KERNEL: Final = re.compile(
    r"(?:usb|hub) [\d.:-]+: (?:"
    r"new [a-zA-Z0-9 +-]+ USB device number \d+ using \w+"
    r"|USB disconnect, device number \d+"
    r"|New USB device found, idVendor=[0-9a-f]{4}, idProduct=[0-9a-f]{4}, bcdDevice=[0-9a-f. ]+"
    r"|Device is not authorized for usage|authorized to connect"
    r"|reset [a-zA-Z0-9 +-]+ USB device number \d+ using \w+"
    r"|(?:device descriptor read|device not accepting|can't set config|unable to enumerate)"
    r"[a-zA-Z0-9 /,#-]*"
    r"|[a-zA-Z0-9 ()-]+ (?:now attached to|now disconnected from) tty(?:USB|ACM)\d+)"
    r"|(?:cdc_acm|cp210x|ch341|ch341-uart|ftdi_sio|pl2303) [\w.:-]+: "
    r"[a-zA-Z0-9 ():,-]*tty(?:USB|ACM)\d+[a-zA-Z0-9 :,-]*"
    r"|.*(?:Out of memory|oom-kill).*"
)

_ADDRESSES: Final = (
    (re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5,}[0-9A-Fa-f]{2}\b"), "<hardware address>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<address>"),
    (re.compile(r"(?<![\w:])(?=[0-9A-Fa-f:]*::|(?:[0-9A-Fa-f]{1,4}:){7})[0-9A-Fa-f:]{3,}"),
     "<address>"),
)  # fmt: skip


def now() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def left(until: Path = UNTIL) -> float:
    """For how many seconds it is still on."""
    try:
        seconds = float(until.read_text(encoding="ascii")) - now()
    except (OSError, ValueError):
        return 0
    return seconds if 0 < seconds <= LONGEST_MINUTES * 60 else 0


def switch_on(minutes: int, until: Path = UNTIL) -> None:
    until.parent.mkdir(mode=0o755, exist_ok=True)
    temporary = until.with_name(".new")
    temporary.write_text(f"{math.floor(now() + minutes * 60)}", encoding="ascii")
    temporary.chmod(0o644)
    os.replace(temporary, until)


def switch_off(until: Path = UNTIL) -> None:
    until.unlink(missing_ok=True)


def ask(*command: str) -> str:
    """What a program of the system answers, or why it did not."""
    try:
        done = subprocess.run(  # nosec B603
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            env={"PATH": "/usr/sbin:/usr/bin", "LC_ALL": "C.UTF-8", "SYSTEMD_COLORS": "0"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"({command[0]}: {type(error).__name__})"
    return done.stdout.strip() or f"({command[0]}: nothing, it ended with {done.returncode})"


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


# -- how things stand ------------------------------------------------------------


def system() -> Iterator[str]:
    release = dict(
        line.split("=", 1) for line in read(Path("/etc/os-release")).splitlines() if "=" in line
    )
    yield f"{release.get('PRETTY_NAME', '?')}, kernel {os.uname().release}"
    try:
        yield f"Secure Boot {'on' if SECURE_BOOT.read_bytes()[-1:] == b'\1' else 'OFF'}"
    except OSError:
        yield "Secure Boot: not known"
    yield f"running on: {ask('/usr/bin/systemd-detect-virt')}"
    yield f"up for {now() / 60:.0f} min, load {os.getloadavg()[0]:.2f}"
    memory = dict(line.split(":", 1) for line in read(Path("/proc/meminfo")).splitlines())
    free, total = memory.get("MemAvailable", "?").strip(), memory.get("MemTotal", "?").strip()
    yield f"memory: {free} free of {total}"
    disk = shutil.disk_usage("/")
    yield f"disk: {disk.free // 2**20} MB free of {disk.total // 2**20} MB"
    yield ask("/usr/bin/dpkg-query", "--show", "--showformat=${Package} ${Version}\n", *PACKAGES)
    yield f"clock: {ask('/usr/bin/timedatectl', 'show', '--property=NTPSynchronized')}"


def units() -> Iterator[str]:
    yield ask("/usr/bin/systemctl", "is-system-running")
    names = [f"{unit}.service" for unit in (*UNITS, *OTHERS)]
    listed = ask(
        "/usr/bin/systemctl", "list-units", "--all", "--plain", "--no-legend", "--full",
        "--output=json", *names,
    )  # fmt: skip
    try:
        for unit in json.loads(listed):
            yield f"{unit['unit']}: {unit['active']}, {unit['sub']}"
    except (ValueError, KeyError, TypeError):
        yield listed


def usb(folder: Path = USB) -> Iterator[str]:
    """Each device by its socket, without its name and serial number."""
    for path in sorted(folder.glob("*-*")):
        if ":" in path.name:
            continue
        kinds = [
            f"{read(one / 'bInterfaceClass')}:{read(one / 'bInterfaceSubClass')}"
            f" {(one / 'driver').resolve().name if (one / 'driver').exists() else 'no driver'}"
            for one in sorted(path.glob(f"{path.name}:*"))
        ]
        yield (
            f"{path.name}: {read(path / 'idVendor')}:{read(path / 'idProduct')},"
            f" admitted {read(path / 'authorized') or '?'},"
            f" serial number {'yes' if read(path / 'serial') else 'no'}; {', '.join(kinds)}"
        )


def network(folder: Path = NETWORK) -> Iterator[str]:
    for path in sorted(folder.iterdir()):
        if path.name == "lo":
            continue
        driver = (path / "device/driver").resolve().name
        yield f"{path.name}: {read(path / 'operstate')}, driver {driver}"
    try:
        addresses = json.loads(ask("/usr/sbin/ip", "-json", "address", "show"))
        routes = json.loads(ask("/usr/sbin/ip", "-json", "route", "show", "default"))
    except ValueError:
        yield "addresses: not known"
        return
    for one in addresses:
        kinds = [f"{a['family']} {a['scope']}" for a in one.get("addr_info", [])]
        yield f"{one.get('ifname')} has addresses: {', '.join(kinds) or 'none'}"
    yield f"ways out (IPv4): {len(routes)}"


def link() -> Iterator[str]:
    yield "joined the app" if JOINED.exists() else "has not joined the app"
    yield ask("/usr/sbin/nft", "list", "counters")


def devices() -> Iterator[str]:
    folder = Path("/usr/lib/cookie-jar-serial")
    if not folder.is_dir():
        yield "no part for serial devices"
        return
    sys.path.insert(0, str(folder))
    # Of the other package, which may be missing.
    boards: Any = importlib.import_module("boards")
    for board in boards.offered().values():
        yield (
            f"{board.tty}: {board.id}, USB {board.vendor}:{board.product},"
            f" unlocked for {boards.unlocked_for(board.id):.0f} s,"
            f" owed a stop: {(boards.OWED / board.id).exists()}"
        )


def messages() -> Iterator[str]:
    journal = ("/usr/bin/journalctl", "--boot", "--no-pager", "--output=short-monotonic",
               "--no-hostname")  # fmt: skip
    chosen = [f"--unit={unit}.service" for unit in UNITS]
    yield ask(*journal, "--lines=30000", *chosen)


def kernel() -> Iterator[str]:
    said = ask("/usr/bin/journalctl", "--boot", "--dmesg", "--no-pager", "--no-hostname",
               "--output=short-monotonic", "--lines=5000")  # fmt: skip
    for line in said.splitlines():
        time_, _, text = line.partition(" kernel: ")
        if KERNEL.fullmatch(text):
            yield f"{time_} {text}"


PARTS: Final[tuple[tuple[str, Callable[[], Iterator[str]]], ...]] = (
    ("System", system),
    ("Services", units),
    ("USB devices", usb),
    ("Serial devices", devices),
    ("Network", network),
    ("The way to the app, and the firewall", link),
    ("What the kernel said about devices", kernel),
    ("What the gateway's services said", messages),
)


def private(joined: Path = JOINED, folder: Path = USB) -> list[str]:
    """Words that are nobody else's business: the names of this machine and of the app's, and
    the serial numbers of the devices, which programs of others may name in a message."""
    words = [os.uname().nodename]
    # A shorter one names no device, and would be found everywhere in the text.
    serials = (read(path / "serial") for path in folder.glob("*-*"))
    words += [serial for serial in serials if len(serial) >= 6]
    try:
        url = str(json.loads(joined.read_text(encoding="utf-8")).get("url", ""))
    except (OSError, ValueError, AttributeError):
        url = ""
    if found := re.match(r"[a-z]+://(\[[^\]]+\]|[^:/]+)", url):
        words.append(found[1])
    return [word for word in words if len(word) > 1 and word not in ("localhost", "gateway")]


def cleaned(text: str, words: list[str]) -> str:
    """The parts above leave these out already. This is for the case that one does not."""
    for pattern, instead in _ADDRESSES:
        text = pattern.sub(instead, text)
    for word in words:
        text = re.sub(rf"(?<!\w){re.escape(word)}(?!\w)", "<name>", text)
    return "".join(ch if ch.isprintable() or ch == "\n" else "?" for ch in text.expandtabs(4))


def report() -> str:
    parts = []
    for title, part in PARTS:
        lines: list[str] = []
        try:
            lines.extend(part())
        except Exception as error:  # the others are worth having all the same
            lines.append(f"(this part failed: {type(error).__name__})")
        parts.append(f"== {title} ==\n" + "\n".join(lines) + "\n")
    text = cleaned("\n".join(parts), private())
    if len(text) > MOST_BYTES:
        # The newest messages are at the end.
        head, tail = text[: MOST_BYTES // 5], text[-MOST_BYTES * 4 // 5 :]
        text = f"{head}\n(... left out ...)\n{tail}"
    return text


def save(path: Path = SAVED) -> None:
    """Where the administrator can fetch it, and nobody else can read it."""
    text = report()
    owner = path.parent.stat()
    # Somebody else owns the folder, so nothing that lies there is followed or kept.
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(text)
        os.fchown(file.fileno(), owner.st_uid, owner.st_gid)
    os.replace(temporary, path)


def state() -> str:
    seconds = left()
    return (
        f"Detailed messages: on for {seconds / 60:.0f} more min."
        if seconds
        else ("Detailed messages: off.")
    )


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cookie-jar-debug", description=__doc__.split("\n\n")[0])
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("status", help="whether detailed messages are on")
    on = actions.add_parser("on", help="switch detailed messages on for a while")
    on.add_argument("--minutes", type=int, default=30, help="1 to 60, 30 if not given")
    actions.add_parser("off", help="switch them off")
    actions.add_parser("save", help=f"write everything to {SAVED}")
    asked = parser.parse_args(arguments)
    if os.geteuid() != 0:
        print("This needs sudo.", file=sys.stderr)
        return 2
    if asked.action == "on":
        if not 1 <= asked.minutes <= LONGEST_MINUTES:
            print(f"Refused: 1 to {LONGEST_MINUTES} minutes.", file=sys.stderr)
            return 1
        switch_on(asked.minutes)
    elif asked.action == "off":
        switch_off()
    elif asked.action == "save":
        save()
        print(f"Saved. Fetch it with: scp gateway@<address>:{SAVED.name} .")
    print(state())
    return 0


if __name__ == "__main__":
    sys.exit(main())
