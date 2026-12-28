"""What of an observation may be shown, kept or sent: the one place that decides.

The parser says what a radio reported. That is personal data, and it stays with
whoever owns the connection to the Biscuit. Everything that shows it, keeps it or
sends it on (the live list, MQTT, the entities) takes a :class:`Sighting`, and
:func:`sighting` is the only way to get one. It applies the operator's choices:

* ``min_rssi``: what was heard more weakly does not exist;
* ``drop_randomised``: neither does a person's device with a randomised address.
  A Wi-Fi client is still counted, without anything about it;
* ``mac_mode``: a Bluetooth device, a Wi-Fi client or whatever a scan was looking
  for is named by what this mode makes of its address. Unless the mode is ``raw``,
  an address in the name that a device gives itself is taken out too. An access
  point keeps its address and its name (ADR-0028).

Nothing is passed on because it was there: a sighting has the fields listed here,
and :func:`telemetry` the ones that a Biscuit is known to send. Names are cut to a
length and to printable characters. They are other people's text all the same.

Pure: no clock, no I/O. docs/security.md has the result as a table, which
tests/test_sighting.py works out from the code.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .identity import MacMode, is_locally_administered, pseudonymise, without_addresses
from .parser import (
    PINEAPPLE,
    PWNAGOTCHI,
    APObservation,
    BTObservation,
    Detection,
    DisconnectObservation,
    ProbeObservation,
    STAObservation,
    Telemetry,
)

BLUETOOTH = "bt"
ACCESS_POINT = "ap"
STATION = "sta"
FOUND = "find"  # something a scan was looking for; ``what`` says which
LOW_POWER = "zigbee"  # Zigbee and Thread: only boards other than a Biscuit hear them
KINDS = (BLUETOOTH, ACCESS_POINT, STATION, FOUND, LOW_POWER)
DISCONNECT = "disconnect"
# ``detail`` of a client that was heard asking for a network.
ASKED = "asked"

# A network name is at most 32 bytes. A Bluetooth name can be longer, and the
# first part of it is what an operator recognises it by.
MAX_NAME = 64
MAX_DETAIL = 64
MAX_NETWORK_NAME = 32

Observation = (
    BTObservation
    | APObservation
    | STAObservation
    | ProbeObservation
    | DisconnectObservation
    | Detection
)
# For isinstance.
OBSERVATIONS = (
    BTObservation,
    APObservation,
    STAObservation,
    ProbeObservation,
    DisconnectObservation,
    Detection,
)


@dataclass(frozen=True)
class LowPowerObservation:
    """A device that was heard on IEEE 802.15.4. No Biscuit reports one."""

    address: str  # its own, of eight octets; or "1A62/0001", which its network gave it
    network: str  # four hexadecimal digits, empty when the frame does not say
    channel: int | None = None
    rssi: int | None = None
    encrypted: bool = False


@dataclass(frozen=True)
class Policy:
    """The operator's choices, and the key that references are made with."""

    mac_mode: MacMode
    mac_hash_key: bytes = field(repr=False)
    min_rssi: int
    # Belongs to the table that the sightings are for (``HeardTable.ref_key``).
    ref_key: bytes = field(repr=False)
    drop_randomised: bool = False


@dataclass(frozen=True)
class Sighting:
    """One observation as it may be shown."""

    kind: str
    id: str = ""  # what the device is called here; empty when only its kind is known
    what: str = ""  # of a ``FOUND``: one of ``parser.DETECTIONS``, or ``DISCONNECT``
    name: str = ""
    detail: str = ""  # Bluetooth: type; access point: security; else what gave it away
    rssi: int | None = None
    channel: int | None = None
    band: str = ""
    network: str = ""  # the address of the access point it was heard with
    asks: str = ""  # the network that a client asked for by name
    # What an iBeacon calls itself. It names one device for good, whatever is done
    # to its address, so it is for the live list and :meth:`published` leaves it out.
    identifier: str = ""
    # For the live list alone: not counted, not published, in no entity.
    live_only: bool = False
    # One of about ten a second that a network sends, not the report of a scan.
    beacon: bool = False
    # Stand for the device, and for the sender of a frame, inside one table: keyed
    # hashes, and no use to anything else.
    ref: str = field(default="", repr=False)
    sender: str = field(default="", repr=False)
    at: str = ""

    def published(self) -> dict[str, Any]:
        """The fields that leave by MQTT or for an entity, by the names they have there."""
        if self.live_only or not self.id:
            raise ValueError(f"a sighting of kind {self.kind} is not for publishing")
        radio = {"channel": self.channel, "band": self.band, "rssi": self.rssi}
        if self.kind == BLUETOOTH:
            return {"id": self.id, "name": self.name, "rssi": self.rssi, "type": self.detail}
        if self.kind == ACCESS_POINT:
            return {"ssid": self.name, "bssid": self.id, **radio, "security": self.detail}
        return {"id": self.id, "bssid": self.network or None, **radio}


def sighting(obs: Observation | LowPowerObservation, policy: Policy) -> Sighting | None:
    """``obs`` as it may be shown; ``None`` when nothing may be known of it."""
    if obs.rssi is not None and obs.rssi < policy.min_rssi:
        return None
    if isinstance(obs, BTObservation):
        if _drops(obs.mac, policy):
            return None
        return Sighting(
            kind=BLUETOOTH,
            id=_shown(obs.mac, policy),
            name=_said(obs.name, MAX_NAME, obs.mac, policy),
            detail=_said(obs.dev_type, MAX_DETAIL, obs.mac, policy),
            rssi=obs.rssi,
            identifier=_printable(obs.identifier, MAX_NAME),
            ref=_ref(BLUETOOTH, obs.mac, policy),
            at=obs.observed_at,
        )
    if isinstance(obs, APObservation):
        return Sighting(
            kind=ACCESS_POINT,
            id=obs.bssid,
            name=_printable(obs.ssid, MAX_NAME),
            detail=_printable(obs.security, MAX_DETAIL),
            rssi=obs.rssi,
            channel=obs.channel,
            band=obs.band,
            beacon=obs.beacon,
            ref=_ref(ACCESS_POINT, obs.bssid, policy),
            at=obs.observed_at,
        )
    if isinstance(obs, STAObservation):
        if obs.mac is None or _drops(obs.mac, policy):
            return Sighting(kind=STATION)
        return Sighting(
            kind=STATION,
            id=_shown(obs.mac, policy),
            rssi=obs.rssi,
            channel=obs.channel,
            band=obs.band,
            network=obs.bssid or "",
            ref=_ref(STATION, obs.mac, policy),
            at=obs.observed_at,
        )
    if isinstance(obs, ProbeObservation):
        if _drops(obs.mac, policy):
            return None
        return Sighting(
            kind=STATION,
            id=_shown(obs.mac, policy),
            detail=ASKED,
            rssi=obs.rssi,
            channel=obs.channel,
            band=obs.band,
            asks=_printable(obs.ssid, MAX_NETWORK_NAME),
            live_only=True,
            ref=_ref(STATION, obs.mac, policy),
        )
    if isinstance(obs, DisconnectObservation):
        return _disconnect(obs, policy)
    if isinstance(obs, LowPowerObservation):
        return _low_power(obs, policy)
    return _detection(obs, policy)


def _low_power(obs: LowPowerObservation, policy: Policy) -> Sighting:
    # Not subject to ``drop_randomised``, which is about people's devices: these are
    # lamps, sensors and locks, and those on Thread choose their address at random.
    given = "/" in obs.address and policy.mac_mode == MacMode.TRUNCATED
    return Sighting(
        kind=LOW_POWER,
        # What a network gave it has no vendor's part to keep.
        id=obs.network + "/XXXX" if given else _shown(obs.address, policy),
        detail="encrypted" if obs.encrypted else "",
        rssi=obs.rssi,
        channel=obs.channel,
        band="2.4GHz",
        network=obs.network,
        live_only=True,
        ref=_ref(LOW_POWER, obs.address, policy),
    )


def _disconnect(obs: DisconnectObservation, policy: Policy) -> Sighting | None:
    # A phone that leaves its network says so under its own address. What claims
    # to come from the network itself is always kept, and is not a phone's.
    by_network = obs.source == obs.bssid
    if not by_network and _drops(obs.source, policy):
        return None
    # Those for everyone and those for one device are told apart, since only the
    # first are always worth a look. Which device it was is not passed on.
    to = "all" if obs.to_all else "one"
    return Sighting(
        kind=FOUND,
        what=DISCONNECT,
        id=obs.source if by_network else _shown(obs.source, policy),
        detail=f"{obs.frame} {to}",
        rssi=obs.rssi,
        channel=obs.channel,
        band=obs.band,
        network=obs.bssid,
        live_only=True,
        ref=_ref(FOUND + DISCONNECT, f"{obs.source}>{obs.bssid}>{to}", policy),
        sender=_ref("sender", obs.source, policy),
    )


def _detection(obs: Detection, policy: Policy) -> Sighting:
    # Kept even when ``drop_randomised`` is on: that option is about people's
    # devices, and to leave out what was searched for because of the kind of
    # address it uses would read as "nothing here".
    network = obs.what == PINEAPPLE  # an access point, shown like any other
    say: Callable[[str, int], str] = (
        _printable if network else lambda text, limit: _said(text, limit, obs.mac, policy)
    )
    # Every Pwnagotchi sends from the same address and is known by its name.
    one = f"{obs.mac}>{obs.name}" if obs.what == PWNAGOTCHI else obs.mac
    return Sighting(
        kind=FOUND,
        what=obs.what,
        id=obs.mac if network else _shown(obs.mac, policy),
        name=say(obs.name, MAX_NAME),
        detail=say(obs.detail, MAX_DETAIL),
        rssi=obs.rssi,
        channel=obs.channel,
        band=obs.band,
        live_only=True,
        ref=_ref(FOUND + obs.what, one, policy),
    )


def _drops(mac: str, policy: Policy) -> bool:
    return policy.drop_randomised and is_locally_administered(mac)


def _shown(mac: str, policy: Policy) -> str:
    return pseudonymise(mac, policy.mac_mode, policy.mac_hash_key)


def _ref(kind: str, one: str, policy: Policy) -> str:
    message = f"{kind}:{one.upper()}".encode("utf-8", "surrogatepass")
    return hashlib.blake2b(message, key=policy.ref_key, digest_size=8).hexdigest()


def _printable(text: str, limit: int) -> str:
    return "".join(ch for ch in text if ch.isprintable()).strip()[:limit]


def _said(text: str, limit: int, mac: str, policy: Policy) -> str:
    """What the device with this address says of itself."""
    if policy.mac_mode != MacMode.RAW:
        # Before it is cut, or part of an address could be left at the end.
        text = without_addresses("".join(ch for ch in text if ch.isprintable()), mac)
    return _printable(text, limit)


# -- the Biscuit's own state ------------------------------------------------------

_WORD = re.compile(r"[A-Za-z0-9_.\-]{1,32}")
_BOUND = 2**53  # beyond it a reader's JSON numbers are no longer exact


def _number(value: object) -> bool:
    return (
        isinstance(value, int | float) and not isinstance(value, bool) and -_BOUND < value < _BOUND
    )


def _word(value: object) -> bool:
    return isinstance(value, str) and _WORD.fullmatch(value) is not None


_TELEMETRY: dict[str, Callable[[object], bool]] = {
    "v": _number,
    "c5Connected": lambda value: isinstance(value, bool),
    "c5State": _word,
    "wroomHeap": _number,
    "c5Heap": _number,
    "wroomCpuMhz": _number,
    "c5CpuMhz": _number,
    "temperatureC": _number,
}


def telemetry(frame: Telemetry) -> dict[str, Any]:
    """What a Biscuit reports of its own state: the known fields, each of its own type.

    The frame is free JSON. A field that newer firmware adds could hold anything,
    also what it hears, so it is left out until it is listed here.
    """
    return {
        name: frame.raw[name]
        for name, fits in _TELEMETRY.items()
        if name in frame.raw and fits(frame.raw[name])
    }
