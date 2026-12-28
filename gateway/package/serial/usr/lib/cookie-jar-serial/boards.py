"""The serial devices that are plugged in, and what somebody at the gateway allowed.

A device gets here only after ``cookie-jar-usb`` admitted it. For each one systemd runs a
ser2net of its own, which offers it at a socket in ``SOCKETS``.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

SOCKETS: Final = Path("/run/cookie-jar-serial")
SYSTEM: Final = Path("/sys/class/tty")
#: A file with the name of a device: it may be sent anything, for good.
TRUSTED: Final = Path("/etc/cookie-jar-serial/trusted")
#: The same until the time in the file, in seconds since the machine started.
UNLOCKED: Final = Path("/run/cookie-jar-serial-unlocked")
LONGEST_UNLOCK_S: Final = 3600
#: A file with the name of a device: it was sent what was unlocked, and not yet a stop.
OWED: Final = Path("/var/lib/cookie-jar-guard")

_TTY: Final = re.compile(r"tty(?:USB|ACM)\d{1,3}")
ID: Final = re.compile(r"[0-9a-f]{16}")


@dataclass(frozen=True, slots=True)
class Board:
    #: Stays the same when the device is plugged in again. It says nothing about it:
    #: the serial number goes into it and stays here.
    id: str
    tty: str
    vendor: str
    product: str
    name: str
    #: Without a serial number the socket it is plugged into is part of ``id``.
    has_serial: bool

    @property
    def socket(self) -> Path:
        return SOCKETS / self.tty / "socket"


def _text(folder: Path, name: str) -> str:
    try:
        return (folder / name).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def look_up(tty: str, system: Path = SYSTEM) -> Board | None:
    """What the kernel says about a serial device, or nothing when it is gone."""
    if not _TTY.fullmatch(tty):
        return None
    try:
        at = (system / tty / "device").resolve(strict=True)
    except OSError:
        return None
    interface = "00"
    for folder in (at, *at.parents):
        if found := _text(folder, "bInterfaceNumber"):
            interface = found
        if vendor := _text(folder, "idVendor"):
            break
    else:
        return None
    product, serial = _text(folder, "idProduct"), _text(folder, "serial")
    # The same rule as in cookie-jar-usb: many cheap adapters share a short number.
    where = serial if len(serial) >= 6 else f"socket {folder.name}"
    known = "\0".join((vendor, product, where, interface))
    name = re.sub(r"[^ A-Za-z0-9._:/+()#-]", "?", _text(folder, "product"))[:40]
    return Board(
        id=hashlib.sha256(known.encode()).hexdigest()[:16],
        tty=tty,
        vendor=vendor,
        product=product,
        name=name,
        has_serial=len(serial) >= 6,
    )


def offered(sockets: Path = SOCKETS, system: Path = SYSTEM) -> dict[str, Board]:
    """Every device that a ser2net offers now, by its id."""
    found: dict[str, Board] = {}
    for path in sorted(sockets.glob("*/socket")):
        board = look_up(path.parent.name, system)
        # Two devices with one serial number: the first keeps the id, the other one is
        # left out, or a command could reach the wrong one.
        if board and board.id not in found:
            found[board.id] = board
    return found


def now() -> float:
    """Does not jump when the clock is set, and goes on while the machine sleeps."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def unlocked_for(board: str, trusted: Path = TRUSTED, unlocked: Path = UNLOCKED) -> float:
    """For how many seconds this device may still be sent anything, 0 for not at all."""
    if not ID.fullmatch(board):
        return 0
    if (trusted / board).is_file():
        return float("inf")
    try:
        left = float((unlocked / board).read_text(encoding="ascii")) - now()
    except (OSError, ValueError):
        return 0
    return left if 0 < left <= LONGEST_UNLOCK_S else 0
