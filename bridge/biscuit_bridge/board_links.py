"""Boards with a text console, reached through Home Assistant (ADR-0070).

Two things that the app and the integration have to agree on.

**The consoles over Bluetooth.** Some firmwares offer the console of their serial port
over Bluetooth as well, so a Bluetooth proxy is enough to reach them. Each does it in its
own way: which service, and what is around a line. That is a :class:`Console`.

**What may be sent.** The integration passes lines on to a board that knows attacks, for
an app that says it wants to listen. It does not take the app's word for it: only a line
on the list here goes out, whole, and the list has the questions, the scans that receive
and what ends them. An attack is not on it, so this is no way around the interlocks that
the Biscuit's attacks are behind (ADR-0005, ADR-0011).

Pure logic, copied into the integration by ``scripts/sync_core.sh``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

# Longer than any line on the list, and what GhostESP's bridge takes at most.
MAX_LINE = 250

_LISTENING = (
    # Who is there, and what it is doing.
    r"version",
    r"info",
    r"shell echo off",
    r"protocolinfo --machine cookiejar",
    r"json (?:on|off)",
    r"state",
    # GhostESP
    r"wdstream (?:status|stop|start -ble|start -wifi -ch auto)",
    r"stop",
    r"scansta",
    # Evil-M5
    r"home",
    r"scan_wifi",
    r"detail_ssid \d{1,3}",
    # The 802.15.4 sniffers
    r"sleep",
    r"receive",
    r"channel(?: \d{1,2})?",
    # The project's own listener. What sets it up is not here: it goes over a cable only.
    r"lines (?:on|off)",
    # Marauder
    r"scanall|sniffbeacon|sniffprobe|remoteid scan|gpsdata|stopscan",
    r"sniffbt(?: -t (?:airtag|ibeacon|flipper|flock|meta))?",
)
_ALLOWED = re.compile("|".join(f"(?:{line})" for line in _LISTENING), re.ASCII)


def may_send(line: str) -> bool:
    """Whether the integration passes this line on. An empty one does nothing anywhere."""
    return line == "" or (len(line) <= MAX_LINE and _ALLOWED.fullmatch(line) is not None)


@dataclass(frozen=True, slots=True)
class Console:
    """A text console over Bluetooth."""

    key: str
    service: str
    write: str
    notify: str
    # Whether each write and each notification is a frame of GhostESP's bridge.
    framed: bool = False


# Nordic's UART service, which many firmwares use. Bruce puts its console on it, with no
# pairing. MeshCore's radios use the same one for something else, and only after pairing.
NUS = Console(
    "nus",
    "6e400001-b5a3-f393-e0a9-e50e24dcca9e",
    "6e400002-b5a3-f393-e0a9-e50e24dcca9e",
    "6e400003-b5a3-f393-e0a9-e50e24dcca9e",
)
# GhostESP's ``blebridge``: a second ESP32 with GhostESP, wired to the first.
GHOSTESP_BRIDGE = Console(
    "ghostesp",
    "47686f73-7445-5350-4272-696467655376",
    "0147686f-7374-4553-5042-726964675852",
    "0247686f-7374-4553-5042-726964675854",
    framed=True,
)
CONSOLES: Mapping[str, Console] = MappingProxyType({c.key: c for c in (NUS, GHOSTESP_BRIDGE)})


# -- the frames of GhostESP's bridge -------------------------------------------
#
# "GB", version, kind, status, flags, the command's number (4 bytes), the length of what
# follows (2 bytes), little end first. One write or notification is one frame.

_MAGIC = b"GB\x01"
_HEADER = 12
_COMMAND = 0x01
_FIRST, _MORE = 0x01, 0x02

DATA = 0x03  # what the board printed
END = 0x04  # the command was handed over; what it prints can still come
FAILED = 0x05  # it was not: the wire between the two boards, above all


@dataclass(frozen=True, slots=True)
class Frame:
    kind: int
    number: int
    data: bytes


def command_frames(line: bytes, number: int, room: int) -> Iterator[bytes]:
    """``line`` in as many frames as it takes when one write carries ``room`` bytes."""
    each = room - _HEADER
    if each < 1:
        raise ValueError("no room for a frame")
    parts = [line[at : at + each] for at in range(0, len(line), each)] or [b""]
    for i, part in enumerate(parts):
        more = i < len(parts) - 1
        flags = (_FIRST if more and i == 0 else 0) | (_MORE if more else 0)
        yield (
            _MAGIC
            + bytes((_COMMAND, 0, flags))
            + number.to_bytes(4, "little")
            + len(part).to_bytes(2, "little")
            + part
        )


def read_frame(data: bytes) -> Frame | None:
    """A frame from the bridge; ``None`` for anything that is not exactly one."""
    if len(data) < _HEADER or not data.startswith(_MAGIC):
        return None
    if int.from_bytes(data[10:12], "little") != len(data) - _HEADER:
        return None
    return Frame(data[3], int.from_bytes(data[6:10], "little"), data[_HEADER:])
