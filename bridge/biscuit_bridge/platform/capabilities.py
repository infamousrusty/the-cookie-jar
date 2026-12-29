"""Capability-id contract (contract v1).

A capability id is a stable, dotted machine token that names *what a device
can do*, independent of any firmware's own command spelling. Every adapter
maps its verbs onto these ids; the dispatcher, the app UI and the MQTT
button layer consume them.

Three classes, by rising risk:

* ``passive`` — receive only; never transmits or probes.
* ``active`` — transmits or probes benign traffic (e.g. a port scan on a
  network the operator has declared theirs); audited.
* ``intrusive`` — attack-class behaviour; behind the three interlocks,
  audited, and refused over MQTT.

Rules (ADR-P14): a capability id's **class is never relaxed** (e.g. an
``intrusive`` id never becomes ``active``); new ids are added additively.
The core set below is frozen at PR-01; serial-firmware PRs extend it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

CAPABILITY_ID_RE = re.compile(r"[a-z][a-z0-9]*(?:\.[a-z0-9]+)+")


class CapabilityClass(StrEnum):
    """Risk class of a capability. String-valued for stable serialisation."""

    PASSIVE = "passive"
    ACTIVE = "active"
    INTRUSIVE = "intrusive"


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    """One capability a device may offer.

    ``params`` lists the names of operator-settable arguments (the value
    allow-list itself lives in each adapter's catalogue, not here).
    """

    id: str
    cls: CapabilityClass
    params: tuple[str, ...]
    description: str


def _cap(id: str, cls: CapabilityClass, description: str, *params: str) -> CapabilitySpec:
    if CAPABILITY_ID_RE.fullmatch(id) is None:
        raise ValueError(f"malformed capability id: {id!r}")
    return CapabilitySpec(id=id, cls=cls, params=tuple(params), description=description)


_P = CapabilityClass.PASSIVE
_A = CapabilityClass.ACTIVE
_I = CapabilityClass.INTRUSIVE

# The frozen core set. Consumed by PR-02 (registry/sessions), PR-03
# (dispatcher + Biscuit adapter) and PR-05 (serial + Marauder). Firmware PRs
# add ids under the same scheme; none of these may change class.
CAPABILITIES: tuple[CapabilitySpec, ...] = (
    _cap("device.info", _P, "Read firmware and device identity (read-only)"),
    _cap("wifi.scan.ap", _P, "Scan for Wi-Fi access points"),
    _cap("wifi.scan.sta", _P, "Scan for Wi-Fi stations"),
    _cap("wifi.scan.all", _P, "Scan for access points and stations together"),
    _cap("wifi.sniff.beacon", _P, "Sniff Wi-Fi beacon frames"),
    _cap("wifi.sniff.probe", _P, "Sniff Wi-Fi probe requests"),
    _cap("ble.scan", _P, "Scan for Bluetooth Low Energy devices", "type"),
    _cap("bt.classic.scan", _P, "Scan for Bluetooth Classic (BR/EDR) devices", "type"),
    _cap("remoteid.scan", _P, "Scan for drone Remote ID broadcasts"),
    _cap("ieee802154.scan", _P, "Listen for Zigbee and Thread devices", "channel"),
    _cap("wifi.ble.scan", _P, "Listen on Wi-Fi and Bluetooth Low Energy at once"),
    _cap("radio.scan.all", _P, "Listen on Wi-Fi, Bluetooth Low Energy and 802.15.4 at once"),
    _cap("gnss.read", _P, "Read the device's GNSS fix"),
    _cap("net.port.scan", _A, "Scan ports on a declared-owned host", "target", "ports"),
    _cap("wifi.attack.deauth", _I, "Transmit Wi-Fi deauthentication frames", "target"),
)

_BY_ID: dict[str, CapabilitySpec] = {c.id: c for c in CAPABILITIES}
if len(_BY_ID) != len(CAPABILITIES):  # pragma: no cover - construction-time guard
    raise ValueError("duplicate capability id in CAPABILITIES")

CAPABILITY_IDS: frozenset[str] = frozenset(_BY_ID)


def is_capability_id(value: str) -> bool:
    """True if ``value`` is a known, frozen capability id."""
    return value in _BY_ID


def capability(value: str) -> CapabilitySpec:
    """Return the spec for a capability id, or raise :class:`KeyError`."""
    return _BY_ID[value]


def capability_class(value: str) -> CapabilityClass:
    """Return the risk class of a capability id, or raise :class:`KeyError`."""
    return _BY_ID[value].cls
