"""The only lines that a board may be sent without somebody at the gateway.

These firmwares know attacks. The app says that it wants to listen, and the gateway does
not take its word for it: a line goes out only if it is on this list as a whole. The list
holds questions, scans that receive, and what ends them. No attack is on it.
"""

from __future__ import annotations

import re
from typing import Final

MAX_LINE: Final = 250

_STOPS: Final = (
    r"stop",
    r"stopscan",
    r"home",
    r"sleep",
    r"wdstream stop",
    r"lines off",
)
_LISTENS: Final = (
    # Who is there, and what it is doing.
    r"version",
    r"info",
    r"shell echo off",
    r"protocolinfo --machine cookiejar",
    r"json (?:on|off)",
    r"state",
    # GhostESP
    r"wdstream (?:status|start -ble|start -wifi -ch auto)",
    r"scansta",
    # Evil-M5
    r"scan_wifi",
    r"detail_ssid \d{1,3}",
    # The 802.15.4 sniffers
    r"receive",
    r"channel(?: \d{1,2})?",
    # The project's own listener
    r"lines on",
    # Marauder
    r"scanall|sniffbeacon|sniffprobe|remoteid scan|gpsdata",
    r"sniffbt(?: -t (?:airtag|ibeacon|flipper|flock|meta))?",
)
_STOP: Final = re.compile("|".join(f"(?:{line})" for line in _STOPS), re.ASCII)
_ALLOWED: Final = re.compile("|".join(f"(?:{line})" for line in _STOPS + _LISTENS), re.ASCII)


def is_stop(line: str) -> bool:
    return _STOP.fullmatch(line) is not None


def may_send(data: bytes) -> bool:
    """Whether ``data`` is whole lines and every one of them is on the list.

    Whole, because half a line would be completed by the next one, and then what the
    board reads is a line that nobody has looked at.
    """
    if not data.endswith(b"\n"):
        return False
    for raw in data[:-1].split(b"\n"):
        line = raw.removesuffix(b"\r")
        if line and (len(line) > MAX_LINE or not _ALLOWED.fullmatch(line.decode("latin-1"))):
            return False
    return True
