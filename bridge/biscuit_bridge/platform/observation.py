"""Live observation contract v1.

A ``LiveObservation`` is the normalised, minimised record an adapter produces
for one observed radio device. It maps onto the receiver's
``CanonicalObservation`` for storage (08-interface-contracts §4) but is the
wire form carried in a live batch and projected to MQTT.

Validation enforces the trust boundary for untrusted device data: bounded
numeric ranges, bounded text, no control characters, and a ``raw`` cap. The
pseudonymisation of ``id`` is the adapter's responsibility; this type records
which mode was applied via ``id_mode``.

What only one kind of observation has is in ``detail`` (:mod:`.details`).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any, Literal, get_args

from . import ids
from .details import DETAILS, Detail
from .errors import CommandError

OBSERVATION_VERSION = 1

Kind = Literal["wifi_ap", "wifi_sta", "ble", "bt_classic", "ieee802154"]
KINDS: frozenset[str] = frozenset(get_args(Kind))

IdMode = Literal["raw", "hashed", "truncated"]
ID_MODES: frozenset[str] = frozenset(get_args(IdMode))

LocationSource = Literal["none", "device_gnss", "survey_fixed"]
LOCATION_SOURCES: frozenset[str] = frozenset(get_args(LocationSource))

# A LoRa radio still reads a signal far below what Wi-Fi or Bluetooth can.
RSSI_MIN, RSSI_MAX = -150, 20
CHANNEL_MIN, CHANNEL_MAX = 1, 233
RAW_MAX_BYTES = 512
SSID_MAX_BYTES = 32
NAME_MAX_CHARS = 64
TEXT_MAX_CHARS = 64


def _no_control_chars(value: str) -> bool:
    return not any(unicodedata.category(c) == "Cc" for c in value)


def _check_text(value: str | None, *, max_chars: int, field: str) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise CommandError("bad_observation", f"{field} must be a string")
    if unicodedata.normalize("NFC", value) != value:
        raise CommandError("bad_observation", f"{field} is not NFC-normalised")
    if not _no_control_chars(value):
        raise CommandError("bad_observation", f"{field} has control characters")
    if len(value) > max_chars:
        raise CommandError("bad_observation", f"{field} longer than {max_chars} chars")


@dataclass(frozen=True, slots=True)
class LiveObservation:
    """One minimised observation (contract v1)."""

    kind: Kind
    rx_ts: str
    device_id: str
    adapter: str
    id: str
    id_mode: IdMode
    firmware: str | None = None
    dev_ts: str | None = None
    ssid: str | None = None
    name: str | None = None
    rssi: int | None = None
    channel: int | None = None
    frequency_mhz: int | None = None
    security: str | None = None
    ble_type: str | None = None
    lat: float | None = None
    lon: float | None = None
    alt_m: float | None = None
    accuracy_m: float | None = None
    location_source: LocationSource = "none"
    raw: str | None = None
    detail: Detail | None = None
    v: int = OBSERVATION_VERSION

    def __post_init__(self) -> None:
        if self.v != OBSERVATION_VERSION:
            raise CommandError("newer_schema", f"observation v={self.v}")
        if self.kind not in KINDS:
            raise CommandError("bad_observation", f"unknown kind {self.kind!r}")
        if self.id_mode not in ID_MODES:
            raise CommandError("bad_observation", f"unknown id_mode {self.id_mode!r}")
        if self.location_source not in LOCATION_SOURCES:
            raise CommandError("bad_observation", "unknown location_source")
        if not ids.is_device_id(self.device_id):
            raise CommandError("bad_observation", "device_id is malformed")
        if not self.adapter or not self.adapter.isascii():
            raise CommandError("bad_observation", "adapter is empty or non-ascii")
        if not isinstance(self.id, str) or not self.id:
            raise CommandError("bad_observation", "id is empty")
        _check_text(self.id, max_chars=TEXT_MAX_CHARS, field="id")
        _check_text(self.security, max_chars=TEXT_MAX_CHARS, field="security")
        _check_text(self.ble_type, max_chars=TEXT_MAX_CHARS, field="ble_type")
        _check_text(self.name, max_chars=NAME_MAX_CHARS, field="name")
        if self.ssid is not None:
            _check_text(self.ssid, max_chars=NAME_MAX_CHARS, field="ssid")
            if len(self.ssid.encode("utf-8")) > SSID_MAX_BYTES:
                raise CommandError("bad_observation", "ssid longer than 32 bytes")
        if self.rssi is not None and not (RSSI_MIN <= self.rssi <= RSSI_MAX):
            raise CommandError("bad_observation", "rssi out of range")
        if self.channel is not None and not (CHANNEL_MIN <= self.channel <= CHANNEL_MAX):
            raise CommandError("bad_observation", "channel out of range")
        if self.frequency_mhz is not None and self.frequency_mhz <= 0:
            raise CommandError("bad_observation", "frequency_mhz must be positive")
        if self.lat is not None and not (-90.0 <= self.lat <= 90.0):
            raise CommandError("bad_observation", "lat out of range")
        if self.lon is not None and not (-180.0 <= self.lon <= 180.0):
            raise CommandError("bad_observation", "lon out of range")
        if self.raw is not None:
            if not isinstance(self.raw, str):
                raise CommandError("bad_observation", "raw must be a string")
            if len(self.raw.encode("utf-8")) > RAW_MAX_BYTES:
                raise CommandError("bad_observation", "raw longer than 512 bytes")
            if self.id_mode != "raw" and self.id and self.id in self.raw:
                raise CommandError("bad_observation", "raw leaks the pseudonymised id")
        if type(self.detail) is not DETAILS.get(self.kind, type(None)):
            raise CommandError("bad_observation", f"wrong detail for {self.kind}")

    def to_dict(self) -> dict[str, Any]:
        """Serialise to the wire form (stable key order)."""
        return {
            "v": self.v,
            "kind": self.kind,
            "rx_ts": self.rx_ts,
            "dev_ts": self.dev_ts,
            "device_id": self.device_id,
            "adapter": self.adapter,
            "firmware": self.firmware,
            "id": self.id,
            "id_mode": self.id_mode,
            "ssid": self.ssid,
            "name": self.name,
            "rssi": self.rssi,
            "channel": self.channel,
            "frequency_mhz": self.frequency_mhz,
            "security": self.security,
            "ble_type": self.ble_type,
            "lat": self.lat,
            "lon": self.lon,
            "alt_m": self.alt_m,
            "accuracy_m": self.accuracy_m,
            "location_source": self.location_source,
            "raw": self.raw,
            "detail": self.detail.to_dict() if self.detail is not None else None,
        }
