"""What another detector on a phone says it found, sent by our own phone app.

The phone app hears nothing itself. A detector beside it, Flock You, tells it of each new
finding, and the app sends that here. So a finding is a claim: it is kept with the name of
who makes it, and is never more than weak evidence, whatever level the detector gave it.
Any program on the phone can tell the app something, and nothing here can tell them apart.

A file is read strictly. It has the fields that are listed here and no others, because what
crosses from a phone to this receiver is decided by a list and not by whoever sends it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from .classification import Classification

FORMAT = "cookie-jar-phone"
VERSION = 1

# By the name of the program, as Android has it.
DETECTORS = {"com.flockyou": "Flock You"}

LEVELS = ("INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL")

# On which radio, or by which other sense, a finding was made: as the phone app names it,
# and as the index does.
RADIOS = {
    "WIFI": "WIFI",
    "BLUETOOTH_LE": "BLE",
    "CELLULAR": "CELLULAR",
    "SATELLITE": "SATELLITE",
    "GNSS": "GNSS",
    "AUDIO": "AUDIO",
    "RF": "RF",
}

# What a finding can be of: a device, or something odd on a radio that is no device.
DEVICE = "device"
ANOMALY = "anomaly"
EVENTS = (DEVICE, ANOMALY)

# The kinds of device that Flock You names, less those that the index has a name of its own
# for. A kind that is not here is kept in the record and is ``OTHER`` in the index, so that
# no name that somebody made up becomes a category.
_KINDS_AS_THEY_ARE = frozenset(
    [
        "ADT_DEVICE",
        "AMAZON_SIDEWALK",
        "ARLO_CAMERA",
        "BASH_BUNNY",
        "BLINK_CAMERA",
        "BLUETOOTH_BEACON",
        "BODY_CAMERA",
        "CCTV_CAMERA",
        "CELLEBRITE_FORENSICS",
        "CELLULAR_ANOMALY",
        "CLEARVIEW_AI",
        "CROWD_ANALYTICS",
        "EUFY_CAMERA",
        "FACIAL_RECOGNITION",
        "FLEET_VEHICLE",
        "FLIPPER_ZERO",
        "FLIPPER_ZERO_SPAM",
        "GENERIC_BLE_TRACKER",
        "GENERIC_HACKING_TOOL",
        "GNSS_ANOMALY",
        "GNSS_JAMMER",
        "GNSS_SPOOFER",
        "GRAYKEY_DEVICE",
        "HACKRF_SDR",
        "HIDDEN_CAMERA",
        "HIDDEN_TRANSMITTER",
        "KEYCROC",
        "L3HARRIS_SURVEILLANCE",
        "LAN_TURTLE",
        "MAN_IN_MIDDLE",
        "MOTOROLA_POLICE_TECH",
        "NEST_CAMERA",
        "NIGHT_VISION",
        "PACKET_SNIFFER",
        "PALANTIR_DEVICE",
        "PENGUIN_SURVEILLANCE",
        "PIGVISION_SYSTEM",
        "POLICE_RADIO",
        "POLICE_VEHICLE",
        "PROXMARK",
        "PTZ_CAMERA",
        "RAVEN_GUNSHOT_DETECTOR",
        "RED_LIGHT_CAMERA",
        "RETAIL_TRACKER",
        "RF_ANOMALY",
        "RF_INTERFERENCE",
        "RF_JAMMER",
        "RING_DOORBELL",
        "ROGUE_AP",
        "SATELLITE_NTN",
        "SCREEN_CRAB",
        "SHARK_JACK",
        "SHOTSPOTTER",
        "SIMPLISAFE_DEVICE",
        "SMART_GLASSES",
        "SPEED_CAMERA",
        "STINGRAY_IMSI",
        "SURVEILLANCE_AIRCRAFT",
        "SURVEILLANCE_INFRASTRUCTURE",
        "SURVEILLANCE_VAN",
        "THERMAL_CAMERA",
        "TILE_TRACKER",
        "TOLL_READER",
        "TRACKING_DEVICE",
        "TRAFFIC_SENSOR",
        "ULTRASONIC_BEACON",
        "ULTRASONIC_JAMMER",
        "UNKNOWN_SURVEILLANCE",
        "USB_RUBBER_DUCKY",
        "VEHICLE_TPMS",
        "VIVINT_DEVICE",
        "WIFI_PINEAPPLE",
        "WYZE_CAMERA",
    ]
)
_KINDS_OF_OURS = {
    "AIRTAG": "AIRTAG",
    "APPLE_FIND_MY_DEVICE": "FMNA_TRACKER",
    "AXON_POLICE_TECH": "AXON",
    "DRONE": "DRONE_REMOTE_ID",
    "FLOCK_SAFETY_CAMERA": "FLOCK",
    "LICENSE_PLATE_READER": "FLOCK",
    "SAMSUNG_SMARTTAG": "SMARTTAG",
}
_ANOMALIES = {
    "WIFI": "WIFI_ANOMALY",
    "CELLULAR": "CELLULAR_ANOMALY",
    "SATELLITE": "SATELLITE_ANOMALY",
    "GNSS": "GNSS_ANOMALY",
    "AUDIO": "ULTRASONIC_ANOMALY",
    "RF": "RF_ANOMALY",
}

# A claim is weak evidence. It is below what the index gives a record for its radio alone.
CONFIDENCE = 0.3
RULE = "builtin.another-detector"

_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_ADDRESS = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NO_TEXT = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")

# 2020 and 2100, in milliseconds since 1970: a clock that was never set says something else.
_FIRST_TIME, _LAST_TIME = 1_577_836_800_000, 4_102_444_800_000


class PhoneFileError(ValueError):
    """Why a file of the phone app is not taken, as the code of an answer."""


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and _NAME.fullmatch(value) is not None


def _is_text(longest: int) -> Callable[[Any], bool]:
    def check(value: Any) -> bool:
        return isinstance(value, str) and 0 < len(value) <= longest and not _NO_TEXT.search(value)

    return check


def _is_whole(least: int, most: int) -> Callable[[Any], bool]:
    def check(value: Any) -> bool:
        return type(value) is int and least <= value <= most

    return check


def _is_real(limit: float) -> Callable[[Any], bool]:
    def check(value: Any) -> bool:
        return type(value) in (int, float) and -limit <= value <= limit

    return check


# Every field that a finding can have, and what may be in it.
_FIELDS: dict[str, Callable[[Any], bool]] = {
    "event": lambda value: value in EVENTS,
    "time": _is_whole(_FIRST_TIME, _LAST_TIME),
    "radio": lambda value: isinstance(value, str) and value in RADIOS,
    "level": lambda value: value in LEVELS,
    "kind": _is_name,
    "method": _is_name,
    "id": lambda value: isinstance(value, str) and _ID.fullmatch(value) is not None,
    "score": _is_whole(0, 100),
    "address": lambda value: isinstance(value, str) and _ADDRESS.fullmatch(value) is not None,
    "name": _is_text(128),
    "network": _is_text(64),
    "maker": _is_text(128),
    "rssi": _is_whole(-150, 20),
    "latitude": _is_real(90.0),
    "longitude": _is_real(180.0),
}
_NEEDED = frozenset({"event", "time", "radio", "level", "kind"})
_ENVELOPE = frozenset({"format", "version", "detector", "findings"})


def read(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The findings of a file, as records that name their fields as the index knows them."""
    if type(document.get("version")) is not int or document["version"] != VERSION:
        raise PhoneFileError("unsupported_phone_version")
    findings = document.get("findings")
    if document.keys() != _ENVELOPE or not isinstance(findings, list) or not findings:
        raise PhoneFileError("invalid_phone_file")
    detector = document["detector"]
    if not isinstance(detector, str) or detector not in DETECTORS:
        raise PhoneFileError("unknown_detector")
    return [_record(finding, detector) for finding in findings]


def _record(finding: Any, detector: str) -> dict[str, Any]:
    if (
        not isinstance(finding, dict)
        or not finding.keys() >= _NEEDED
        or not finding.keys() <= _FIELDS.keys()
        or not all(_FIELDS[name](value) for name, value in finding.items())
        or ("latitude" in finding) != ("longitude" in finding)
    ):
        raise PhoneFileError("invalid_phone_finding")
    record = {
        "_source_format": FORMAT,
        "_source_collection": "phone",
        "detector": detector,
        "recordType": f"PHONE:{finding['event'].upper()}",
        "radioType": RADIOS[finding["radio"]],
        "timestamp": finding["time"],
        "claimedKind": finding["kind"],
        "claimedLevel": finding["level"],
        "Method": finding.get("method", finding["kind"]),
        "claimId": finding.get("id"),
        "claimedScore": finding.get("score"),
        "MAC": finding.get("address"),
        "SSID": finding.get("network"),
        "deviceName": finding.get("name"),
        "claimedMaker": finding.get("maker"),
        "RSSI": finding.get("rssi"),
        "Latitude": finding.get("latitude"),
        "Longitude": finding.get("longitude"),
    }
    return {name: value for name, value in record.items() if value is not None}


def about(document: Mapping[str, Any]) -> dict[str, Any]:
    """What a file that was read says of itself."""
    return {
        "source_format": FORMAT,
        "source_version": document.get("version"),
        "source_detector": document.get("detector"),
    }


def classify(record: Mapping[str, Any], radio: str) -> Classification:
    """What a finding is stored as: the detector's word for it, as weak evidence.

    A record can also come here from a file that only says it is one of these. Then the same
    lists hold, and nothing that is not in them gets into the index as a category.
    """
    detector, level = record.get("detector"), record.get("claimedLevel")
    evidence = [
        f"claimed-by:{detector if detector in tuple(DETECTORS) else 'unknown'}",
        f"its-level:{level if level in LEVELS else 'unknown'}",
    ]
    if record.get("recordType") == f"PHONE:{ANOMALY.upper()}":
        category = _ANOMALIES.get(radio, "OTHER")
    else:
        kind = record.get("claimedKind")
        known = kind if isinstance(kind, str) else ""
        category = _KINDS_OF_OURS.get(known) or (known if known in _KINDS_AS_THEY_ARE else "OTHER")
    return Classification(radio, category, CONFIDENCE, RULE, tuple(evidence))
