"""The lines a Biscuit prints, as a recording of them has them.

``bridge/biscuit_bridge/parser.py`` reads the same lines as they arrive over Bluetooth,
and reads the same in them: ``tests/fixtures/device_lines.v1.json`` says what, and the
tests of both go through it. ``DATA:NODEAP`` and ``DATA:NODEBT`` are not in the vendor's
documentation. They are what a node of the Biscuit's mesh heard and the hub passed on
(read from the firmware, v1.7.0), with the node's address behind the record.

A name is whatever a stranger's radio sent, commas and addresses included, so the other
fields are found from the end of the line. Nothing on a line is quoted.

What a recording holds about people's devices rather than about networks and beacons
(``STA``, ``PROBE``, ``DEAUTH``) is not kept. The kinds that are not in ``_FRAMES`` either
are read by the bridge only.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from operator import itemgetter
from typing import Any

# What a Biscuit says of itself and not of what it hears. ``{`` begins its telemetry.
ABOUT_ITSELF = ("STATUS:", "RSP:", "ERROR:", "TIME:", "DATA:STATS:")
TELEMETRY = "{"

_ADDRESS = re.compile(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}")
_RADIOS = frozenset({"WIFI", "BLE", "UNKNOWN", ""})


class NoObservation(ValueError):
    """A line in which there is no observation. The text is a code that says why."""


def read_line(line: str) -> dict[str, Any]:
    """The observation on one line, or ``NoObservation``."""
    if line.startswith((*ABOUT_ITSELF, TELEMETRY)):
        raise NoObservation("no_supported_records")
    prefix, _, rest = line.partition(":")
    if prefix != "DATA":
        raise NoObservation("invalid_stream_line")
    frame, _, body = rest.partition(":")
    return read_record(frame, body)


def read_record(frame: str, body: str) -> dict[str, Any]:
    """The observation in the fields behind ``DATA:<frame>:``."""
    frame = frame.strip().upper()
    known = _FRAMES.get(frame)
    if known is None:
        raise NoObservation("unsupported_biscuit_frame")
    collection, read = known
    return {
        "type": "DATA:" + frame,
        **read(body),
        "_record_type": "DATA:" + frame,
        "_source_collection": collection,
        "_source_format": "biscuit_stream",
    }


def _from_the_end(body: str, count: int) -> list[str]:
    """What is before the last ``count`` fields, and these."""
    fields = [field.strip() for field in body.rsplit(",", count)]
    if len(fields) != count + 1:
        raise NoObservation("invalid_field_count")
    return fields


def _behind_the_address(body: str, count: int) -> list[str]:
    """The address, the name, and the ``count`` fields behind it."""
    address, _, rest = body.partition(",")
    return [address.strip(), *_from_the_end(rest, count)]


def _address(text: str) -> str:
    if not _ADDRESS.fullmatch(text):
        raise NoObservation("invalid_address")
    return text


def _number(text: str, low: int, high: int, code: str) -> int:
    try:
        number = int(text)
    except ValueError:
        raise NoObservation(code) from None
    if not low <= number <= high:
        raise NoObservation(code)
    return number


def _signal(text: str) -> int | None:
    """The signal, or ``None`` for one that no radio measures: 127 stands for "not known"."""
    number = _number(text, -128, 127, "invalid_rssi")  # one octet
    # A transmitter right beside the antenna reads a little above 0 dBm.
    return number if -120 <= number <= 20 else None


def _channel(text: str) -> int:
    return _number(text, 0, 255, "invalid_channel")  # one octet on the air


def _access_point(body: str) -> dict[str, Any]:
    # SSID,BSSID,Channel,RSSI,Security
    ssid, bssid, channel, rssi, security = _from_the_end(body, 4)
    return {
        "Type": "WIFI",
        "SSID": ssid,
        "BSSID": _address(bssid),
        "Channel": _channel(channel),
        "RSSI": _signal(rssi),
        "Security": security,
    }


def _access_point_of_a_node(body: str) -> dict[str, Any]:
    # SSID,BSSID,Channel,RSSI,Security,NodeMAC
    record, node = _from_the_end(body, 1)
    return {**_access_point(record), "NodeMAC": _address(node)}


def _bluetooth(body: str) -> dict[str, Any]:
    # Name,MAC,RSSI,Type[,Payload][,SF=XX]
    fields = body.split(",")
    last = next((i for i in range(len(fields) - 1, 0, -1) if _is_address(fields[i])), None)
    if last is None:
        raise NoObservation("invalid_address")
    return _bluetooth_record(fields, last, fields[last + 3 :])


def _bluetooth_of_a_node(body: str) -> dict[str, Any]:
    # Name,MAC,RSSI,Type,NodeMAC[,SF=XX]
    fields = body.split(",")
    last = next((i for i in range(len(fields) - 1, 3, -1) if _is_address(fields[i])), None)
    if last is None or not _is_address(fields[last - 3]):
        raise NoObservation("invalid_address")
    record = _bluetooth_record(fields, last - 3, fields[last + 1 :])
    return {**record, "NodeMAC": fields[last].strip()}


def _is_address(field: str) -> bool:
    return _ADDRESS.fullmatch(field.strip()) is not None


def _bluetooth_record(fields: list[str], at: int, optional: list[str]) -> dict[str, Any]:
    if len(fields) < at + 3:
        raise NoObservation("invalid_field_count")
    payload = flags = None
    for field in map(str.strip, optional):
        if field.upper().startswith("SF="):
            flags = field[3:] if re.fullmatch(r"[0-9A-Fa-f]{1,4}", field[3:]) else None
        elif payload is None:
            payload = field or None
    return {
        "Type": fields[at + 2].strip(),
        "Name": ",".join(fields[:at]).strip(),
        "MAC": fields[at].strip(),
        "RSSI": _signal(fields[at + 1]),
        "Payload": payload,
        "SF": flags,
    }


def _flock(body: str) -> dict[str, Any]:
    # MAC,Name,RSSI,Serial,Method[,Radio]. A radio that is not known here, or was left
    # empty, still shows in where the signal is, and that is hardly ever above 0 dBm.
    has_radio = body.rpartition(",")[2].strip().upper() in _RADIOS
    read = []
    problem = NoObservation("invalid_field_count")
    for count in (4, 3) if has_radio else (3, 4):
        try:
            fields = _behind_the_address(body, count)
            signal = _signal(fields[2])
        except NoObservation as err:
            problem = err
            continue
        if signal is not None:
            read.append((signal > 0, signal, fields))
    if not read:
        raise problem
    _, signal, (address, name, _, serial, method, *radio) = min(read, key=itemgetter(0))
    return {
        "Type": "FLOCK",
        "MAC": _address(address),
        "Name": name,
        "RSSI": signal,
        "Serial": serial,
        "Method": method,
        "Radio": radio[0] if radio else None,
    }


def _flock_signature(body: str) -> dict[str, Any]:
    # MAC,RSSI,Channel,SignatureCode,SignatureProfile: found by a mark, and never one
    # with what DATA:FLOCK found.
    address, rssi, channel, code, profile = _from_the_end(body, 4)
    return {
        "Type": "FLOCK_SIGNATURE",
        "detectionCategory": "FLOCK_SIGNATURE",
        "MAC": _address(address),
        "RSSI": _signal(rssi),
        "Channel": _channel(channel) if channel else None,
        "Radio": "WIFI",
        "SignatureCode": code,
        "SignatureProfile": profile,
    }


def _meta(body: str) -> dict[str, Any]:
    # MAC,Name,RSSI,CompanyId,Method
    address, name, rssi, company, method = _behind_the_address(body, 3)
    return {
        "Type": "META",
        "MAC": _address(address),
        "Name": name,
        "RSSI": _signal(rssi),
        "CompanyId": company,
        "Method": method,
    }


_FRAMES: dict[str, tuple[str, Callable[[str], dict[str, Any]]]] = {
    "AP": ("wifi", _access_point),
    "BEACON": ("wifi", _access_point),
    "NODEAP": ("wifi", _access_point_of_a_node),
    "BT": ("bluetooth", _bluetooth),
    "NODEBT": ("bluetooth", _bluetooth_of_a_node),
    "FLOCK": ("flock", _flock),
    "FLOCKSIG": ("flocksig", _flock_signature),
    "META": ("meta", _meta),
}
# Where the records of a frame belong, by its name.
COLLECTIONS = {frame: collection for frame, (collection, _) in _FRAMES.items()}
