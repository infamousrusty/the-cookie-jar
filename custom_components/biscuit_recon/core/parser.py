"""Parser for the Biscuit line-delimited text protocol.

Scope and provenance
---------------------
This parses the Biscuit's **publicly documented BLE GATT integration surface**
(the same protocol the Biscuit Manager app uses), plus the inter-MCU UART
telemetry frames from the firmware analysis.

Sources (see docs/biscuit-ble-protocol.md):
  * CodeHedge Biscuit-Wiki — 3rd-party integration / commands reference.
  * nsmiller007/biscuit-ble-scanner — independent reference client.

VERIFIED protocol (from those sources):
  Commands:  CMD:<command>:[param=value,...]
  Responses stream back as line-delimited text with these prefixes:
    DATA:AP:SSID,BSSID,Channel,RSSI,Security
    DATA:STA:Station,BSSID,Channel,RSSI
    DATA:BT:Name,MAC,RSSI,Type[,PayloadHex][,SF=XX]
    RSP:<command>:<result>                  (e.g. RSP:stopscan:OK)
    STATUS:<code>:<text>                    (e.g. STATUS:1:Ready)
    ERROR:<text>
    TIME:REQUEST:                           (device asks host for time)
  Confirmed commands: scanap, scanall, sniffbt (type=all), stopscan.

Also handled (from the firmware UART analysis):
    {"v":1,...}  JSON telemetry / error frames on the inter-MCU UART bridge.

Treat every parsed value as UNTRUSTED input from an external radio: device
names and SSIDs are attacker-controllable. Never eval, format into a shell, or
interpolate into a topic without sanitising (see ``mqtt_publisher.slugify``).
The parser never raises; it returns ``Unknown`` with a reason instead.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")

# Device types the firmware classifies under BT scanning.
KNOWN_BT_TYPES = {"BLE", "CLASSIC", "MESHTASTIC", "AXON", "IBEACON"}

# 5 GHz Wi-Fi channel numbers, used only to label an AP's band.
FIVE_GHZ_CHANNELS = set(range(32, 178))

MAX_LINE_LEN = 512


def _utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _band(channel: int) -> str:
    return "5GHz" if channel in FIVE_GHZ_CHANNELS else "2.4GHz"


def _valid_channel(channel: int) -> bool:
    return 0 <= channel <= 255  # one octet on the air


def _valid_rssi(rssi: int) -> bool:
    # A transmitter right beside the antenna reads a little above 0 dBm. The
    # upper bound is the one the observation contract has.
    return -120 <= rssi <= 20


@dataclass(frozen=True)
class BTObservation:
    mac: str
    rssi: int
    dev_type: str
    name: str = ""
    payload_hex: str | None = None
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def is_known_type(self) -> bool:
        return self.dev_type.upper() in KNOWN_BT_TYPES


@dataclass(frozen=True)
class APObservation:
    ssid: str
    bssid: str
    channel: int
    rssi: int
    security: str
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def band(self) -> str:
        return _band(self.channel)


@dataclass(frozen=True)
class STAObservation:
    """A Wi-Fi station (client) record from scanall.

    The layout is the vendor's documented one, and what a real device prints.
    Firmware that prints something else is allowed for: what cannot be read is
    ``None``.
    """

    mac: str | None = None
    bssid: str | None = None  # the access point it was heard talking to
    channel: int | None = None
    rssi: int | None = None
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def band(self) -> str:
        return "" if self.channel is None else _band(self.channel)


@dataclass(frozen=True)
class RspFrame:
    command: str
    result: str
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def ok(self) -> bool:
        return self.result.upper() == "OK"


@dataclass(frozen=True)
class StatusFrame:
    code: str
    text: str
    observed_at: str = field(default_factory=_utcnow_iso)


@dataclass(frozen=True)
class ErrorFrame:
    error: str
    raw: dict | None = None
    observed_at: str = field(default_factory=_utcnow_iso)


@dataclass(frozen=True)
class TimeRequest:
    observed_at: str = field(default_factory=_utcnow_iso)


@dataclass(frozen=True)
class Telemetry:
    raw: dict
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def c5_connected(self) -> bool | None:
        v = self.raw.get("c5Connected")
        return bool(v) if v is not None else None


@dataclass(frozen=True)
class Unknown:
    line: str
    reason: str
    observed_at: str = field(default_factory=_utcnow_iso)


ParseResult = (
    BTObservation
    | APObservation
    | STAObservation
    | RspFrame
    | StatusFrame
    | ErrorFrame
    | TimeRequest
    | Telemetry
    | Unknown
)


def parse_line(line: str) -> ParseResult:
    """Classify and parse one logical line. Never raises."""
    if line is None:
        return Unknown(line="", reason="none")

    text = line.strip("\r\n").strip()
    if not text:
        return Unknown(line="", reason="empty")
    if len(text) > MAX_LINE_LEN:
        return Unknown(line=text[:64] + "...", reason="oversize")

    if text.startswith("{"):
        return _parse_json_frame(text)
    if text.startswith("DATA:AP:"):
        return _parse_ap_record(text[len("DATA:AP:") :])
    if text.startswith("DATA:STA:"):
        return _parse_sta_record(text[len("DATA:STA:") :])
    if text.startswith("DATA:BT:"):
        return _parse_bt_record(text[len("DATA:BT:") :])
    if text.startswith("RSP:"):
        return _parse_rsp(text[len("RSP:") :])
    if text.startswith("STATUS:"):
        return _parse_status(text[len("STATUS:") :])
    if text.startswith("ERROR:"):
        return ErrorFrame(error=text[len("ERROR:") :].strip())
    if text.startswith("TIME:REQUEST"):
        return TimeRequest()

    return Unknown(line=text, reason="unrecognised_prefix")


def _parse_json_frame(text: str) -> ParseResult:
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return Unknown(line=text, reason="bad_json")
    if not isinstance(obj, dict):
        return Unknown(line=text, reason="json_not_object")
    if obj.get("event") == "error":
        return ErrorFrame(error=str(obj.get("error", "unknown")), raw=obj)
    return Telemetry(raw=obj)


def _parse_bt_record(payload: str) -> ParseResult:
    # Name,MAC,RSSI,Type[,PayloadHex][,SF=XX]. A device may put anything in its
    # name, commas and addresses included, and nothing after the address looks
    # like one. So the last address is the device's, and the name is all before it.
    parts = [p.strip() for p in payload.split(",")]
    if len(parts) < 4:
        return Unknown(line="DATA:BT:" + payload, reason="too_few_fields")
    at = next((i for i in range(len(parts) - 1, 0, -1) if _MAC_RE.match(parts[i])), 0)
    if at == 0:
        return Unknown(line="DATA:BT:" + payload, reason="bad_mac")
    if len(parts) - at < 3:
        return Unknown(line="DATA:BT:" + payload, reason="too_few_fields")
    name = ",".join(payload.split(",")[:at]).strip()
    mac, rssi_s, dev_type = parts[at : at + 3]
    payload_hex = parts[at + 3] or None if len(parts) > at + 3 else None

    try:
        rssi = int(rssi_s)
    except ValueError:
        return Unknown(line="DATA:BT:" + payload, reason="bad_rssi")
    if not _valid_rssi(rssi):
        return Unknown(line="DATA:BT:" + payload, reason="rssi_out_of_range")
    if not dev_type:
        return Unknown(line="DATA:BT:" + payload, reason="empty_type")

    return BTObservation(
        mac=mac.upper(),
        rssi=rssi,
        dev_type=dev_type.upper(),
        name=name,
        payload_hex=payload_hex,
    )


def _parse_ap_record(payload: str) -> ParseResult:
    # SSID,BSSID,Channel,RSSI,Security. SSID may be empty; split from the right
    # so a comma inside the SSID does not shift the fixed trailing fields.
    parts = payload.rsplit(",", 4)
    if len(parts) != 5:
        return Unknown(line="DATA:AP:" + payload, reason="too_few_fields")
    ssid, bssid, chan_s, rssi_s, security = (p.strip() for p in parts)

    if not _MAC_RE.match(bssid):
        return Unknown(line="DATA:AP:" + payload, reason="bad_bssid")
    try:
        channel = int(chan_s)
    except ValueError:
        return Unknown(line="DATA:AP:" + payload, reason="bad_channel")
    if not _valid_channel(channel):
        return Unknown(line="DATA:AP:" + payload, reason="bad_channel")
    try:
        rssi = int(rssi_s)
    except ValueError:
        return Unknown(line="DATA:AP:" + payload, reason="bad_rssi")
    if not _valid_rssi(rssi):
        return Unknown(line="DATA:AP:" + payload, reason="rssi_out_of_range")

    return APObservation(
        ssid=ssid,
        bssid=bssid.upper(),
        channel=channel,
        rssi=rssi,
        security=security,
    )


def _whole(text: str) -> int | None:
    try:
        return int(text)
    except ValueError:
        return None


def _parse_sta_record(payload: str) -> ParseResult:
    # Station,BSSID,Channel,RSSI. A field that cannot be read is left out
    # instead of losing the station.
    fields = [p.strip() for p in payload.split(",")]
    if not any(fields):
        return Unknown(line="DATA:STA:" + payload, reason="empty")
    if len(fields) < 4 or not _MAC_RE.match(fields[0]):
        return _parse_other_sta_record(fields)
    station, bssid, channel, rssi = fields[0], fields[1], _whole(fields[2]), _whole(fields[3])
    return STAObservation(
        mac=station.upper(),
        bssid=bssid.upper() if _is_one_device(bssid) else None,
        channel=channel if channel is not None and _valid_channel(channel) else None,
        rssi=rssi if rssi is not None and _valid_rssi(rssi) else None,
    )


def _parse_other_sta_record(fields: list[str]) -> STAObservation:
    """A station record in another layout: only what can be told without its order."""
    mac = next((f.upper() for f in fields if _MAC_RE.match(f)), None)
    # Only below zero, where a number cannot be a channel.
    numbers = (n for n in map(_whole, fields) if n is not None)
    rssi = next((n for n in numbers if n < 0 and _valid_rssi(n)), None)
    return STAObservation(mac=mac, rssi=rssi)


def _is_one_device(address: str) -> bool:
    """Whether an address is one device's, not a group's, a broadcast or all zeros."""
    if not _MAC_RE.match(address):
        return False
    octets = bytes.fromhex(address.replace(":", ""))
    return not octets[0] & 1 and any(octets)


def _parse_rsp(payload: str) -> ParseResult:
    # RSP:<command>:<result>
    parts = payload.split(":", 1)
    command = parts[0].strip()
    result = parts[1].strip() if len(parts) > 1 else ""
    if not command:
        return Unknown(line="RSP:" + payload, reason="empty_command")
    return RspFrame(command=command, result=result)


def _parse_status(payload: str) -> ParseResult:
    # STATUS:<code>:<text>
    parts = payload.split(":", 1)
    code = parts[0].strip()
    text = parts[1].strip() if len(parts) > 1 else ""
    return StatusFrame(code=code, text=text)
