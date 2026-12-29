"""From what a board's adapter reports to an observation that ``sighting`` takes.

An adapter speaks the platform's contract (``platform/observation.py``), the same for every
firmware. The live list, and the operator's choices about privacy, were made for what a
Biscuit reports. This is the one step between the two, so that a phone heard by a GhostESP
board is listed, named and left out exactly as one that a Biscuit heard.

Pure: no I/O, no state.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from .parser import APObservation, BTObservation, STAObservation
from .sighting import LowPowerObservation, Observation

_NETWORK = re.compile(r"bssid=((?:[0-9A-F]{2}:){5}[0-9A-F]{2})")


def observation(payload: Mapping[str, Any]) -> Observation | LowPowerObservation | None:
    """``payload``: a ``LiveObservation`` in its wire form. ``None`` for a kind that this
    list has no place for."""
    make = _KINDS.get(str(payload.get("kind")))
    # Whoever hashed or cut the address before had a key of its own; it would be wrong to
    # take that for an address here. Adapters give it as it was heard.
    return None if make is None or payload.get("id_mode") != "raw" else make(payload)


def _access_point(seen: Mapping[str, Any]) -> Observation | None:
    if seen["channel"] is None or seen["rssi"] is None:
        return None
    return APObservation(
        ssid=seen["ssid"] or "",
        bssid=seen["id"],
        channel=seen["channel"],
        rssi=seen["rssi"],
        security=seen["security"] or "",
    )


def _client(seen: Mapping[str, Any]) -> Observation:
    network = _NETWORK.fullmatch(seen["raw"] or "")
    return STAObservation(
        mac=seen["id"],
        bssid=network[1] if network else None,
        channel=seen["channel"],
        rssi=seen["rssi"],
    )


def _bluetooth(kind: str) -> Callable[[Mapping[str, Any]], Observation | None]:
    def make(seen: Mapping[str, Any]) -> Observation | None:
        if seen["rssi"] is None:
            return None
        return BTObservation(
            mac=seen["id"],
            rssi=seen["rssi"],
            dev_type=seen["ble_type"] or kind,
            name=seen["name"] or "",
        )

    return make


def _low_power(seen: Mapping[str, Any]) -> LowPowerObservation:
    detail = seen["detail"]
    return LowPowerObservation(
        address=seen["id"],
        network=detail["pan_id"] or "",
        channel=seen["channel"],
        rssi=seen["rssi"],
        encrypted=detail["secured"],
    )


_KINDS: Mapping[str, Callable[[Mapping[str, Any]], Observation | LowPowerObservation | None]] = {
    "wifi_ap": _access_point,
    "wifi_sta": _client,
    "ble": _bluetooth("BLE"),
    "bt_classic": _bluetooth("CLASSIC"),
    "ieee802154": _low_power,
}
