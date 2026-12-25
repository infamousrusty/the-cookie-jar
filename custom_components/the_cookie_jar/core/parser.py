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
    DATA:STA:<fields>                       (station records; fields per firmware)
    DATA:BT:Name,MAC,RSSI,Type[,PayloadHex]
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


def _valid_rssi(rssi: int) -> bool:
    return -120 <= rssi <= 0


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
        return "5GHz" if self.channel in FIVE_GHZ_CHANNELS else "2.4GHz"


@dataclass(frozen=True)
class STAObservation:
    """A Wi-Fi station record from scanall.

    The public protocol documents that ``scanall`` emits ``DATA:STA:`` records
    but does not fix their field semantics, so we preserve the raw fields and
    only best-effort extract a MAC and RSSI for filtering. Do not over-interpret.
    """

    fields: tuple[str, ...]
    mac: str | None = None
    rssi: int | None = None
    observed_at: str = field(default_factory=_utcnow_iso)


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
    # Documented order is positional: Name,MAC,RSSI,Type[,PayloadHex].
    parts = payload.split(",")
    if len(parts) < 4:
        return Unknown(line="DATA:BT:" + payload, reason="too_few_fields")
    name, mac, rssi_s, dev_type = (p.strip() for p in parts[:4])
    payload_hex = parts[4].strip() if len(parts) >= 5 and parts[4].strip() else None

    if not _MAC_RE.match(mac):
        return Unknown(line="DATA:BT:" + payload, reason="bad_mac")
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
    if not 0 <= channel <= 255:  # one octet on the air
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


def _parse_sta_record(payload: str) -> ParseResult:
    fields = tuple(p.strip() for p in payload.split(","))
    if not any(fields):
        return Unknown(line="DATA:STA:" + payload, reason="empty")
    mac = next((f.upper() for f in fields if _MAC_RE.match(f)), None)
    rssi = None
    for f in fields:
        try:
            v = int(f)
        except ValueError:
            continue
        if _valid_rssi(v):
            rssi = v
            break
    return STAObservation(fields=fields, mac=mac, rssi=rssi)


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
