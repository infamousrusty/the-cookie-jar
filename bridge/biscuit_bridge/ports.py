"""The serial ports that Home Assistant sees, and which of them a board can be on.

Home Assistant lists the ports of its own machine and, from 2026.5 on, those that an
ESPHome device offers over Wi-Fi. From 2026.9 on it also says which integrations and
apps use each. That is what keeps this app off a Zigbee or Z-Wave stick: a port in use is
shown with the name of its user and cannot be chosen.

What Home Assistant answers is checked field by field, and a serial number is not passed
on: it identifies the operator's hardware and nothing here needs it.

Pure: no I/O, no state.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum

MAX_PORTS = 64
_TEXT_CHARS = 64

_LOCAL = re.compile(r"/dev/[\w./:+@\-]{1,200}")
_NETWORK = re.compile(r"esphome-hass://[^\s\x00-\x1f]{1,400}")
_USB_ID = re.compile(r"[0-9A-Fa-f]{4}")

# What the USB numbers say. The first line of each is a chip that many boards have, so it
# is a hint for the person at the screen and never proof of a firmware.
_KNOWN_USB: dict[tuple[str, str], str] = {
    ("303A", "1001"): "ESP32 with its own USB port (C3, C5, C6, H2 or S3)",
    ("10C4", "EA60"): "CP210x cable, as on many ESP32 boards",
    ("1A86", "7523"): "CH340 cable, as on many ESP32 boards",
    ("1A86", "55D4"): "CH9102 cable, as on many ESP32 boards",
    ("1915", "154B"): "Nordic 802.15.4 sniffer",
}


def usb_hint(vendor: str, product: str) -> str:
    """What usually has these USB numbers (four capital hexadecimal digits each), or nothing."""
    return _KNOWN_USB.get((vendor, product), "")


class Route(StrEnum):
    CABLE = "cable"
    NETWORK = "network"  # an ESPHome serial proxy


class Use(StrEnum):
    FREE = "free"
    # This Home Assistant does not say who uses it: the person has to know.
    NOT_KNOWN = "not_known"
    USED = "used"
    ABSENT = "absent"


@dataclass(frozen=True, slots=True)
class Port:
    locator: str
    route: Route
    use: Use
    title: str = ""
    hint: str = ""
    used_by: tuple[str, ...] = ()
    # Home Assistant takes it for a stick of these integrations, though none uses it.
    looks_like: tuple[str, ...] = ()
    # The operator has allowed the app this port. One over the network needs no such
    # permission of the Supervisor: it is reached through Home Assistant.
    allowed: bool = False
    # A device of this app is on it already.
    ours: bool = False

    @property
    def can_ask(self) -> bool:
        """Whether the app may open it to find out what is there."""
        return self.allowed and not self.ours and self.use in (Use.FREE, Use.NOT_KNOWN)


def read_ports(
    answer: object, *, allowed: Collection[str] = (), ours: Collection[str] = (), app: str = ""
) -> tuple[Port, ...]:
    """Home Assistant's answer to ``usb/list_serial_ports``.

    ``allowed``: the ports in the app's options. ``ours``: those of the registered devices.
    ``app``: this app's own name with the Supervisor, whose use of a port is not another's.
    """
    if not isinstance(answer, list):
        return ()
    ports: dict[str, Port] = {}
    for raw in answer[:MAX_PORTS]:
        if (port := _port(raw, frozenset(allowed), frozenset(ours), app)) is not None:
            ports.setdefault(port.locator, port)
    return tuple(ports.values())


def _port(raw: object, allowed: frozenset[str], ours: frozenset[str], app: str) -> Port | None:
    if not isinstance(raw, dict) or not isinstance(locator := raw.get("device"), str):
        return None
    if _LOCAL.fullmatch(locator) and ".." not in locator:
        route = Route.CABLE
    elif _NETWORK.fullmatch(locator):
        route = Route.NETWORK
    else:
        return None
    # A port has two names, and either can be the one in the options.
    names = {locator}
    if isinstance(real := raw.get("resolved_device"), str):
        names.add(real)
    users = _users(raw.get("consumers"), app)
    if raw.get("present") is False:
        use = Use.ABSENT
    elif users is None:
        use = Use.NOT_KNOWN
    else:
        use = Use.USED if users else Use.FREE
    vid, pid = _usb(raw.get("vid")), _usb(raw.get("pid"))
    looks_like = raw.get("matching_integrations")
    return Port(
        locator=locator,
        route=route,
        use=use,
        title=_text(raw.get("description")) or _text(raw.get("manufacturer")),
        hint=usb_hint(vid, pid),
        used_by=users or (),
        looks_like=tuple(filter(None, map(_text, looks_like[:8])))
        if isinstance(looks_like, list)
        else (),
        allowed=route is Route.NETWORK or bool(names & allowed),
        ours=bool(names & ours),
    )


def _users(raw: object, app: str) -> tuple[str, ...] | None:
    """Who uses a port, but for this app; ``None`` when that is not said."""
    if not isinstance(raw, list):
        return None
    others = [
        user for user in raw[:8] if not (isinstance(user, dict) and app and user.get("slug") == app)
    ]
    # One that cannot be read is still somebody.
    return tuple(_text(u.get("title")) if isinstance(u, dict) else "" for u in others)


def _usb(raw: object) -> str:
    return raw.upper() if isinstance(raw, str) and _USB_ID.fullmatch(raw) else ""


def _text(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    shown = "".join(ch for ch in raw if unicodedata.category(ch)[0] != "C")
    return shown.strip()[:_TEXT_CHARS]
