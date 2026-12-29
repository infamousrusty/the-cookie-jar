"""From where a device is to a link with it: the one place that knows the routes (ADR-0070).

A registered device has an :class:`~biscuit_bridge.platform.registry.Endpoint`: the kind
of route and where on it. This turns that into a ``LinkOpener``. Finder, session and
adapters get the same thing for every route, so a new one is added here and nowhere else.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from enum import StrEnum

from .board_links import CONSOLES
from .gateways import Gateways, is_locator
from .ha_boards import HaBoards
from .platform.registry import Endpoint
from .transports.lines import LineTransport
from .transports.link import LinkOpener, tcp_link
from .transports.serial import serial_link

_PATH = re.compile(r"/dev/[\w./:+@\-]{1,200}")
_ESPHOME = re.compile(r"esphome-hass://esphome/[^\s\x00-\x1f]{1,400}")
_CONSOLE = re.compile(r"([a-z0-9_]{1,16})@([0-9A-F]{2}(?::[0-9A-F]{2}){5})")
_HOST = re.compile(r"(\[[0-9A-Fa-f:]{2,45}\]|[A-Za-z0-9.\-]{1,253}):(\d{1,5})")


class RouteKind(StrEnum):
    """``Endpoint.transport``. Stored, so a word here never changes its meaning."""

    SERIAL = "serial"  # /dev/serial/by-id/…
    TCP = "tcp"  # host:port, on the local network
    HA_BLUETOOTH = "ha_bluetooth"  # console@AA:BB:CC:DD:EE:FF
    HA_SERIAL = "ha_serial"  # esphome-hass://esphome/…
    GATEWAY = "gateway"  # the id of the machine/the id of its device


#: Those that need the integration to be loaded.
BEHIND_HA = frozenset({RouteKind.HA_BLUETOOTH, RouteKind.HA_SERIAL})


def link_opener(
    endpoint: Endpoint,
    home_assistant: HaBoards | None = None,
    gateways: Gateways | None = None,
    stops: Sequence[str] = (),
) -> LinkOpener:
    """How to open a link to ``endpoint``. Raises ``ValueError`` when it makes no sense.

    ``stops`` are the lines that end a scan of the board. A gateway sends them when this app
    is gone; on the other routes there is nobody who could.
    """
    where = endpoint.locator
    if home_assistant is None and endpoint.transport in BEHIND_HA:
        raise ValueError("this route goes through Home Assistant")
    match endpoint.transport:
        case RouteKind.SERIAL if _PATH.fullmatch(where) and ".." not in where:
            return serial_link(where)
        case RouteKind.TCP if (to := _HOST.fullmatch(where)) and 0 < int(to[2]) < 65536:
            return tcp_link(to[1].strip("[]"), int(to[2]))
        case RouteKind.HA_BLUETOOTH if home_assistant and (at := _CONSOLE.fullmatch(where)):
            if at[1] in CONSOLES:
                return home_assistant.bluetooth(at[2], at[1])
        case RouteKind.HA_SERIAL if home_assistant and _ESPHOME.fullmatch(where):
            return home_assistant.serial(where)
        case RouteKind.GATEWAY if gateways is not None and is_locator(where):
            return gateways.opener(where, stops)
    # Not what it was: a locator is sensitive.
    raise ValueError(f"no such place on the route {endpoint.transport!r}")


def line_transport(
    endpoint: Endpoint,
    home_assistant: HaBoards | None = None,
    gateways: Gateways | None = None,
    stops: Sequence[str] = (),
) -> LineTransport:
    """Lines of text to and from ``endpoint``, for the boards with a console."""
    opener = link_opener(endpoint, home_assistant, gateways, stops)
    return LineTransport(opener, name=endpoint.transport)
