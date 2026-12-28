"""Which boards are within reach of Home Assistant's Bluetooth (ADR-0070).

A board that offers something over Bluetooth says so in its advertisements, by the number
of the service. Home Assistant collects them from every proxy and from the host's own
adapter, so the app can suggest a board instead of asking for an address. It is a
suggestion: the board is then asked who it is (``platform/finder.py``), and the operator
adds it.

Not every radio that can be seen can be used this way. The mesh radios want a PIN before
they talk, and a Bluetooth proxy gives none unless it is configured for that one radio.
They are listed all the same, with what to do instead, because "nothing found" would be wrong.

Pure: no I/O, no state.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .board_links import GHOSTESP_BRIDGE, NUS

MAX_BOARDS = 64
_NAME_CHARS = 32
_ADDRESS = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}")
MESHTASTIC_SERVICE = "6ba1b218-15a8-461f-9fa8-5dcae273eafd"
_MESHCORE_NAME = "MeshCore-"


class Reach(StrEnum):
    READY = "ready"
    # Heard, but only by proxies that make no connections.
    NO_CONNECTIONS = "no_connections"
    # It wants a PIN: use its USB cable or its Wi-Fi.
    NEEDS_PIN = "needs_pin"


@dataclass(frozen=True, slots=True)
class Nearby:
    address: str
    name: str
    # What it looks like; empty when the service is one that many devices have.
    looks_like: str
    # The console to open, a key of ``board_links.CONSOLES``; empty when there is none.
    console: str
    reach: Reach
    rssi: int | None = None


def boards(heard: Iterable[Mapping[str, Any]]) -> list[Nearby]:
    """The boards among what Home Assistant hears, the strongest first."""
    found = {board.address: board for one in heard if (board := _board(one)) is not None}
    return sorted(
        found.values(),
        key=lambda b: (b.reach is not Reach.READY, -(b.rssi or -999), b.address),
    )[:MAX_BOARDS]


def _board(one: Mapping[str, Any]) -> Nearby | None:
    address, services = one.get("address"), one.get("service_uuids")
    if not isinstance(address, str) or not _ADDRESS.fullmatch(address):
        return None
    if not isinstance(services, list):
        return None
    offers = {service.lower() for service in services if isinstance(service, str)}
    name = _name(one.get("name"))
    rssi = one.get("rssi")
    if GHOSTESP_BRIDGE.service in offers:
        looks_like, console = "ghostesp", GHOSTESP_BRIDGE.key
    elif MESHTASTIC_SERVICE in offers:
        looks_like, console = "meshtastic", ""
    elif NUS.service in offers and name.startswith(_MESHCORE_NAME):
        looks_like, console = "meshcore", ""
    elif NUS.service in offers:
        looks_like, console = "bruce" if name == "Bruce" else "", NUS.key
    else:
        return None
    reach = Reach.READY if one.get("connectable") is True else Reach.NO_CONNECTIONS
    return Nearby(
        address=address,
        name="" if name == address else name,
        looks_like=looks_like,
        console=console,
        reach=reach if console else Reach.NEEDS_PIN,
        rssi=rssi if isinstance(rssi, int) and -130 <= rssi <= 20 else None,
    )


def _name(value: object) -> str:
    """A name that a stranger's device chose, fit to be shown."""
    if not isinstance(value, str):
        return ""
    printable = (c for c in value if unicodedata.category(c)[0] not in "CZ" or c == " ")
    return "".join(printable).strip()[:_NAME_CHARS]
