#!/usr/bin/python3 -I
"""See, admit and forget the USB devices of the gateway.

USBGuard keeps every device from the kernel's drivers until a rule admits it. This
command writes those rules. It admits serial adapters, boards and radio sticks, and
nothing else: a keyboard, a disk or a network adapter is refused whoever asks.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess  # nosec B404
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

SYSTEM: Final = Path("/sys/bus/usb/devices")
#: There only with the package for serial devices.
SERIAL: Final = Path("/usr/sbin/cookie-jar-serial")
RULES: Final = Path("/etc/cookie-jar-gateway/usb.d")
DAEMON: Final = "usbguard.service"

#: Class and subclass of an interface that may be admitted, ``*`` for any subclass.
#: See https://www.usb.org/defined-class-codes
ADMITTED: Final = {
    "02:02": "serial",
    "0a:*": "serial",
    "ff:*": "maker's own",
    "fe:01": "firmware update",
}
#: Only to say what was refused.
REFUSED: Final = {
    "01": "sound",
    "02": "network or modem",
    "03": "keyboard, mouse or other input",
    "06": "camera",
    "07": "printer",
    "08": "disk",
    "09": "hub with something else in it",
    "0b": "smart card",
    "0e": "video",
    "e0": "wireless adapter",
}

_FIELD: Final = re.compile(
    r'(?P<name>[a-z-]+) (?P<value>"(?:[^"\\]|\\.)*"|\{[^{}]*\}|[0-9a-f*:]+)(?: |$)'
)
_LINE: Final = re.compile(r"(?P<number>\d+): (?P<target>allow|block|reject) (?P<fields>.*)")


class Refused(Exception):
    """Why a device cannot be admitted."""


@dataclass(frozen=True, slots=True)
class Device:
    number: int
    allowed: bool
    #: As USBGuard writes them, with quotation marks and escapes, for use in a rule.
    fields: dict[str, str]

    @classmethod
    def parse(cls, line: str) -> Device:
        found = _LINE.fullmatch(line.strip())
        if not found:
            raise ValueError("USBGuard's answer cannot be read")
        rest, fields, at = found["fields"], {}, 0
        while at < len(rest):
            field = _FIELD.match(rest, at)
            if not field:
                raise ValueError("USBGuard's answer cannot be read")
            fields[field["name"]] = field["value"]
            at = field.end()
        if not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", fields.get("id", "")):
            raise ValueError("USBGuard's answer cannot be read")
        return cls(int(found["number"]), found["target"] == "allow", fields)

    @property
    def interfaces(self) -> tuple[str, ...]:
        return tuple(
            re.findall(
                r"[0-9a-f]{2}:[0-9a-f]{2}:[0-9a-f]{2}", self.fields.get("with-interface", "")
            )
        )

    @property
    def is_hub(self) -> bool:
        return bool(self.interfaces) and all(i.startswith("09:") for i in self.interfaces)

    def shown(self, name: str) -> str:
        """A text that the device chose itself, safe to put on a screen."""
        inner = self.fields.get(name, '""')[1:-1]
        return re.sub(r"[^ A-Za-z0-9._:/+()#-]", "?", inner)[:40]

    def kinds(self) -> str:
        names = []
        for interface in self.interfaces:
            major, minor, _ = interface.split(":")
            names.append(
                ADMITTED.get(f"{major}:{minor}")
                or ADMITTED.get(f"{major}:*")
                or REFUSED.get(major, f"class {major}")
            )
        return ", ".join(dict.fromkeys(names)) or "nothing that can be used"

    def rule(self) -> str:
        """The rule that admits this device and no other, or ``Refused``."""
        if not self.interfaces:
            raise Refused("it offers nothing that can be used")
        for interface in self.interfaces:
            major, minor, _ = interface.split(":")
            if f"{major}:{minor}" not in ADMITTED and f"{major}:*" not in ADMITTED:
                raise Refused(f"it is or contains: {REFUSED.get(major, f'class {major}')}")
        serial = self.fields.get("serial", '""')
        parts = ["allow", "id", self.fields["id"], "serial", serial]
        # Many cheap adapters have no serial number, or all the same short one. Then
        # the socket that the device is plugged into has to be part of the rule.
        if len(serial) - 2 < 6:
            parts += ["via-port", self.fields["via-port"]]
        # The exact list: firmware that adds a keyboard later is a new device.
        parts += ["with-interface", "equals", "{", *self.interfaces, "}"]
        return " ".join(parts)


def usbguard(*arguments: str) -> str:
    done = subprocess.run(  # nosec B603
        ["/usr/bin/usbguard", *arguments], check=True, capture_output=True, text=True, timeout=20
    )
    return done.stdout


def devices() -> list[Device]:
    return [Device.parse(line) for line in usbguard("list-devices").splitlines() if line.strip()]


def settled(seconds: float = 10) -> list[Device]:
    """The devices once usbguard answers again after its restart."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return devices()
        except subprocess.CalledProcessError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


def rule_file(rule: str, folder: Path) -> Path:
    return folder / f"50-{hashlib.sha256(rule.encode()).hexdigest()[:16]}.conf"


def reload_rules() -> None:
    subprocess.run(  # nosec B603
        ["/usr/bin/systemctl", "restart", DAEMON], check=True, timeout=60
    )


def show(found: list[Device]) -> str:
    rows = [("NUMBER", "STATE", "ID", "SOCKET", "SERIAL", "NAME", "WHAT IT IS")]
    for device in found:
        if device.is_hub:
            continue
        rows.append(
            (
                str(device.number),
                "admitted" if device.allowed else "blocked",
                device.fields["id"],
                device.shown("via-port"),
                device.shown("serial") or "none",
                device.shown("name"),
                device.kinds(),
            )
        )
    if len(rows) == 1:
        return "No USB device is plugged in."
    wide = [max(len(row[at]) for row in rows) for at in range(len(rows[0]))]
    return "\n".join(
        "  ".join(text.ljust(wide[at]) for at, text in enumerate(row)).rstrip() for row in rows
    )


def _one(number: int) -> Device:
    for device in devices():
        if device.number == number and not device.is_hub:
            return device
    raise Refused("there is no device with this number. The numbers change when one is replugged")


def admit(number: int, folder: Path = RULES) -> str:
    device = _one(number)
    rule = device.rule()
    target = rule_file(rule, folder)
    # Not in the folder: usbguard reads every file there, whatever its name.
    temporary = folder.with_name(".usb-rule.new")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(f"{rule}\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, target)
    reload_rules()
    return f"Admitted: {device.shown('name') or device.fields['id']}"


def stop_serial(device: Device, system: Path = SYSTEM) -> None:
    """End what the app started on it. Once it is blocked, nothing gets there any more."""
    port = device.fields.get("via-port", "").strip('"')
    if not SERIAL.is_file() or not re.fullmatch(r"\d+-\d+(?:\.\d+)*", port):
        return
    for interface in sorted(system.glob(f"{port}:*")):
        for tty in (*interface.glob("ttyUSB*"), *interface.glob("tty/ttyACM*")):
            # What it has to say is for the person who asked. It is blocked either way.
            subprocess.run(  # nosec B603
                [str(SERIAL), "lock", tty.name], stdout=subprocess.DEVNULL, timeout=60
            )


def forget(number: int, folder: Path = RULES) -> str:
    device = _one(number)
    target = rule_file(device.rule(), folder)
    if not target.is_file():
        raise Refused("no rule of its own admits this device")
    stop_serial(device)
    target.unlink()
    reload_rules()
    return f"Forgotten: {device.shown('name') or device.fields['id']}"


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cookie-jar-usb", description=__doc__.split("\n\n")[0])
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="show what is plugged in")
    for name, words in (("admit", "let the gateway use a device"), ("forget", "block it again")):
        actions.add_parser(name, help=words).add_argument("number", type=int)
    asked = parser.parse_args(arguments)
    if os.geteuid() != 0:
        print("This needs sudo.", file=sys.stderr)
        return 2
    try:
        if asked.action == "list":
            print(show(devices()))
        elif asked.action == "admit":
            print(admit(asked.number))
        else:
            print(forget(asked.number))
        if asked.action != "list":
            print(f"\nThe numbers are new now:\n\n{show(settled())}")
    except Refused as why:
        print(f"Refused: {why}.", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"USBGuard does not answer: {(error.stderr or '').strip()[:200]}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
