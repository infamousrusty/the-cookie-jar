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
    DATA:BEACON: as DATA:AP:, one for each beacon
    DATA:PROBE:Client,SSID,Channel,RSSI     (an empty SSID asks for any network)
    DATA:DEAUTH:Source,Destination,BSSID,Channel,RSSI,deauth|disassoc
    DATA:PWN:Name,MAC,Channel,RSSI,pwnagotchi,Captures
    DATA:PINE:SSID,MAC,Channel,RSSI,Reason
    DATA:FLOCK:MAC,Name,RSSI,Serial,Method[,Radio]
    DATA:FLOCKSIG:MAC,RSSI,Channel,WIE4|WIEC,FY1
    DATA:STATS:Beacons,Probes,Deauths,Data,EAPOL,MinRSSI,MaxRSSI
    RSP:<command>:<result>                  (e.g. RSP:stopscan:OK)
    STATUS:<code>:<text>                    (e.g. STATUS:1:Ready)
    ERROR:<text>
    TIME:REQUEST:                           (device asks host for time)
  Confirmed commands: see docs/command-catalogue.md.

READ FROM THE FIRMWARE (v1.7.52, static analysis; the vendor describes these
scans, iBeacons excepted, but not their records, and no device's output has been
seen yet):
    DATA:FINDMY:MAC,RSSI,AIRTAG|FMNA|DULT,1
    DATA:META:MAC,Name,RSSI,CompanyId,Method
    DATA:NYANBOX:MAC,Name,RSSI,Level,Version,Rank,Match,Unlocked
    DATA:BISCUIT:MAC,Name,RSSI,Method,Board
    DATA:IBEACON:MAC,RSSI,UUID,Major,Minor,TxPower,Count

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
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial

_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")

# Device types the firmware classifies under BT scanning.
KNOWN_BT_TYPES = {"BLE", "CLASSIC", "MESHTASTIC", "AXON", "IBEACON", "AIRTAG", "FMNA", "DULT"}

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
    # What an iBeacon calls itself. It names one device for good, whatever is
    # done to its address, so it is for the live list and is not published.
    identifier: str = ""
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
    # One beacon of many a second (sniffbeacon), not a scan's report.
    beacon: bool = False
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
class ProbeObservation:
    """A Wi-Fi client asking for a network, by name or (``ssid`` empty) for any."""

    mac: str
    ssid: str = ""
    channel: int | None = None
    rssi: int | None = None

    @property
    def band(self) -> str:
        return "" if self.channel is None else _band(self.channel)


@dataclass(frozen=True)
class DisconnectObservation:
    """A frame that tells a device to leave its network (deauthentication, disassociation).

    Networks send them now and then. Many, or one addressed to everybody, are
    how such an attack looks. The sender's address is easily forged.
    """

    source: str
    bssid: str
    frame: str  # "deauth" | "disassoc"
    to_all: bool
    channel: int | None = None
    rssi: int | None = None

    @property
    def band(self) -> str:
        return "" if self.channel is None else _band(self.channel)

    def shown_id(self, hide: Callable[[str], str]) -> str:
        """The sender as it may be shown: a network's own address, or a device's hidden."""
        return self.source if self.source == self.bssid else hide(self.source)


# What a ``Detection`` can be of.
PWNAGOTCHI = "pwnagotchi"
PINEAPPLE = "pineapple"
FLOCK = "flock"
META = "meta"
NYANBOX = "nyanbox"
BISCUIT = "biscuit"
DETECTIONS = (PWNAGOTCHI, PINEAPPLE, FLOCK, META, NYANBOX, BISCUIT)


@dataclass(frozen=True)
class Detection:
    """Equipment a scan was looking for, by the marks the firmware knows it by.

    A lead, not a proof. ``detail`` is what the firmware went by, or what the
    equipment says of itself.
    """

    what: str  # one of DETECTIONS
    mac: str
    rssi: int
    name: str = ""
    detail: str = ""
    channel: int | None = None

    @property
    def band(self) -> str:
        return "" if self.channel is None else _band(self.channel)

    def shown_id(self, hide: Callable[[str], str]) -> str:
        """An access point's address as it is, like any other's; whatever else it is, hidden."""
        return self.mac if self.what == PINEAPPLE else hide(self.mac)


@dataclass(frozen=True)
class FrameCounts:
    """How many Wi-Fi frames the Biscuit has counted since its scan began."""

    beacons: int
    probes: int
    deauths: int
    data: int
    eapol: int
    weakest: int | None = None
    strongest: int | None = None


# What went wrong when a Biscuit says so, as a code: a command it rejects, and an
# error of its own. Its text for it is for ``identity.device_words``.
BISCUIT_REFUSED = "biscuit_refused"
BISCUIT_ERROR = "biscuit_error"


@dataclass(frozen=True)
class RspFrame:
    command: str
    result: str
    observed_at: str = field(default_factory=_utcnow_iso)

    @property
    def ok(self) -> bool:
        return self.result.upper() == "OK"

    @property
    def refusal(self) -> str | None:
        """Why the Biscuit rejected the command, in its words; ``None`` when it did not.

        ``ERROR``, ``ERROR:<reason>`` or, for ``flocksig``, ``ERROR,<reason>``.
        """
        word, reason = self.result[:5], self.result[5:].lstrip(":, ")
        if word.upper() != "ERROR":
            return None
        return reason or "refused"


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
    | ProbeObservation
    | DisconnectObservation
    | Detection
    | FrameCounts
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
    if text.startswith("DATA:"):
        return _parse_data(text)
    if text.startswith("RSP:"):
        return _parse_rsp(text[len("RSP:") :])
    if text.startswith("STATUS:"):
        return _parse_status(text[len("STATUS:") :])
    if text.startswith("ERROR:"):
        return ErrorFrame(error=text[len("ERROR:") :].strip())
    if text.startswith("TIME:REQUEST"):
        return TimeRequest()

    return Unknown(line=text, reason="unrecognised_prefix")


def _parse_data(text: str) -> ParseResult:
    kind, _, payload = text[len("DATA:") :].partition(":")
    parse = _RECORDS.get(kind)
    if parse is None:
        return Unknown(line=text, reason="unrecognised_prefix")
    return parse(payload)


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


def _parse_ap_record(payload: str, *, kind: str = "AP") -> ParseResult:
    # SSID,BSSID,Channel,RSSI,Security. SSID may be empty; split from the right
    # so a comma inside the SSID does not shift the fixed trailing fields.
    line = f"DATA:{kind}:{payload}"
    parts = payload.rsplit(",", 4)
    if len(parts) != 5:
        return Unknown(line=line, reason="too_few_fields")
    ssid, bssid, chan_s, rssi_s, security = (p.strip() for p in parts)

    if not _MAC_RE.match(bssid):
        return Unknown(line=line, reason="bad_bssid")
    try:
        channel = int(chan_s)
    except ValueError:
        return Unknown(line=line, reason="bad_channel")
    if not _valid_channel(channel):
        return Unknown(line=line, reason="bad_channel")
    try:
        rssi = int(rssi_s)
    except ValueError:
        return Unknown(line=line, reason="bad_rssi")
    if not _valid_rssi(rssi):
        return Unknown(line=line, reason="rssi_out_of_range")

    return APObservation(
        ssid=ssid,
        bssid=bssid.upper(),
        channel=channel,
        rssi=rssi,
        security=security,
        beacon=kind == "BEACON",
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


def _in_range(text: str, valid: Callable[[int], bool]) -> int | None:
    """The number a field holds, or ``None`` when it holds none that is possible."""
    value = _whole(text)
    return value if value is not None and valid(value) else None


def _parse_probe_record(payload: str) -> ParseResult:
    # Client,SSID,Channel,RSSI, split so that a comma in the name stays in it.
    mac, _, rest = payload.partition(",")
    parts = rest.rsplit(",", 2)
    if len(parts) != 3 or not _MAC_RE.match(mac.strip()):
        return Unknown(line="DATA:PROBE:" + payload, reason="bad_record")
    return ProbeObservation(
        mac=mac.strip().upper(),
        ssid=parts[0].strip(),
        channel=_in_range(parts[1], _valid_channel),
        rssi=_in_range(parts[2], _valid_rssi),
    )


_BROADCAST = "FF:FF:FF:FF:FF:FF"
_DISCONNECT_FRAMES = frozenset({"deauth", "disassoc"})


def _parse_disconnect_record(payload: str) -> ParseResult:
    # Source,Destination,BSSID,Channel,RSSI,Type
    fields = [p.strip() for p in payload.split(",")]
    if len(fields) != 6 or not all(_MAC_RE.match(address) for address in fields[:3]):
        return Unknown(line="DATA:DEAUTH:" + payload, reason="bad_record")
    source, destination, bssid = (address.upper() for address in fields[:3])
    frame = fields[5].lower()
    if frame not in _DISCONNECT_FRAMES:
        return Unknown(line="DATA:DEAUTH:" + payload, reason="bad_type")
    return DisconnectObservation(
        source=source,
        bssid=bssid,
        frame=frame,
        to_all=destination == _BROADCAST,
        channel=_in_range(fields[3], _valid_channel),
        rssi=_in_range(fields[4], _valid_rssi),
    )


def _detection(
    line: str, what: str, mac: str, rssi: str, name: str = "", detail: str = "", channel: str = ""
) -> ParseResult:
    signal = _in_range(rssi, _valid_rssi)
    if not _MAC_RE.match(mac.strip()):
        return Unknown(line=line, reason="bad_mac")
    if signal is None:
        return Unknown(line=line, reason="bad_rssi")
    return Detection(
        what=what,
        mac=mac.strip().upper(),
        rssi=signal,
        name=name.strip(),
        detail=detail.strip(),
        channel=_in_range(channel, _valid_channel),
    )


def _parse_pwnagotchi_record(payload: str) -> ParseResult:
    # Name,MAC,Channel,RSSI,pwnagotchi,Captures. The name is theirs to choose.
    line = "DATA:PWN:" + payload
    parts = payload.rsplit(",", 5)
    if len(parts) != 6:
        return Unknown(line=line, reason="too_few_fields")
    name, mac, channel, rssi, _identity, captures = parts
    count = _in_range(captures, lambda n: n >= 0)
    return _detection(
        line, PWNAGOTCHI, mac, rssi, name, "" if count is None else str(count), channel
    )


def _parse_pineapple_record(payload: str) -> ParseResult:
    # SSID,MAC,Channel,RSSI,Reason
    line = "DATA:PINE:" + payload
    parts = payload.rsplit(",", 4)
    if len(parts) != 5:
        return Unknown(line=line, reason="too_few_fields")
    ssid, mac, channel, rssi, reason = parts
    return _detection(line, PINEAPPLE, mac, rssi, ssid, reason, channel)


def _after_name(payload: str, count: int) -> list[str] | None:
    """The address, the name and the ``count`` fields behind it.

    The name is whatever a stranger's radio sent, commas included, so the
    fields are counted from the end. Otherwise a comma would be enough to stay
    out of the results.
    """
    mac, _, rest = payload.partition(",")
    fields = rest.rsplit(",", count)
    return [mac, *(f.strip() for f in fields)] if len(fields) == count + 1 else None


_RADIOS = frozenset({"WIFI", "BLE", "UNKNOWN"})


def _parse_flock_record(payload: str) -> ParseResult:
    # MAC,Name,RSSI,Serial,Method[,Radio]
    line = "DATA:FLOCK:" + payload
    has_radio = payload.rpartition(",")[2].strip().upper() in _RADIOS
    found = [
        parts
        for count in ((4, 3) if has_radio else (3, 4))
        if (parts := _after_name(payload, count))
    ]
    if not found:
        return Unknown(line=line, reason="too_few_fields")
    # A radio not known here still shows in where the signal is.
    parts = next((p for p in found if _in_range(p[2], _valid_rssi) is not None), found[0])
    mac, name, rssi, serial, method = parts[:5]
    return _detection(line, FLOCK, mac, rssi, name or serial, method)


def _parse_flock_signature_record(payload: str) -> ParseResult:
    # MAC,RSSI,Channel,WIE4|WIEC,FY1
    line = "DATA:FLOCKSIG:" + payload
    parts = payload.split(",")
    if len(parts) != 5:
        return Unknown(line=line, reason="too_few_fields")
    mac, rssi, channel, method, _profile = parts
    return _detection(line, FLOCK, mac, rssi, "", method, channel)


def _parse_meta_record(payload: str) -> ParseResult:
    # MAC,Name,RSSI,CompanyId,Method
    line = "DATA:META:" + payload
    parts = _after_name(payload, 3)
    if parts is None:
        return Unknown(line=line, reason="too_few_fields")
    mac, name, rssi, _company, method = parts
    return _detection(line, META, mac, rssi, name, method)


def _parse_nyanbox_record(payload: str) -> ParseResult:
    # MAC,Name,RSSI,Level,Version,Rank,Match,Unlocked. All but the first three
    # are empty, or -1, when only part of its announcement was heard.
    line = "DATA:NYANBOX:" + payload
    parts = _after_name(payload, 6)
    if parts is None:
        return Unknown(line=line, reason="too_few_fields")
    mac, name, rssi, level, version, rank, _match, unlocked = parts
    known = _in_range(level, lambda n: n >= 0)
    said = [
        "" if known is None else f"level {known}",
        *(field for field in (rank, version) if field != "-1"),
        "jammer unlocked" if unlocked == "1" else "",
    ]
    return _detection(line, NYANBOX, mac, rssi, name, ", ".join(filter(None, said)))


def _parse_biscuit_record(payload: str) -> ParseResult:
    # MAC,Name,RSSI,Method,Board
    line = "DATA:BISCUIT:" + payload
    parts = _after_name(payload, 3)
    if parts is None:
        return Unknown(line=line, reason="too_few_fields")
    mac, name, rssi, method, board = parts
    # Only one that announces its model is certain, and only that names a board.
    how = method.upper()
    return _detection(line, BISCUIT, mac, rssi, name, (how == "MODEL" and board) or how)


_TRACKERS = frozenset({"AIRTAG", "FMNA", "DULT"})


def _parse_tracker_record(payload: str) -> ParseResult:
    # MAC,RSSI,Family,1
    line = "DATA:FINDMY:" + payload
    parts = [p.strip() for p in payload.split(",")]
    if len(parts) < 3 or not _MAC_RE.match(parts[0]):
        return Unknown(line=line, reason="bad_record")
    rssi, family = _in_range(parts[1], _valid_rssi), parts[2].upper()
    if rssi is None:
        return Unknown(line=line, reason="bad_rssi")
    if family not in _TRACKERS:
        return Unknown(line=line, reason="bad_type")
    return BTObservation(mac=parts[0].upper(), rssi=rssi, dev_type=family)


_UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}(?:-?[0-9A-Fa-f]{4}){3}-?[0-9A-Fa-f]{12}$")


def _parse_ibeacon_record(payload: str) -> ParseResult:
    # MAC,RSSI,UUID,Major,Minor,TxPower,Count
    line = "DATA:IBEACON:" + payload
    parts = [p.strip() for p in payload.split(",")]
    if len(parts) < 5 or not _MAC_RE.match(parts[0]):
        return Unknown(line=line, reason="bad_record")
    rssi = _in_range(parts[1], _valid_rssi)
    major, minor = (_in_range(p, lambda n: 0 <= n <= 0xFFFF) for p in parts[3:5])
    if rssi is None:
        return Unknown(line=line, reason="bad_rssi")
    if not _UUID_RE.match(parts[2]) or major is None or minor is None:
        return Unknown(line=line, reason="bad_uuid")
    return BTObservation(
        mac=parts[0].upper(),
        rssi=rssi,
        dev_type="IBEACON",
        identifier=f"{parts[2].upper()} {major}/{minor}",
    )


def _parse_counts_record(payload: str) -> ParseResult:
    # Beacons,Probes,Deauths,Data,EAPOL,MinRSSI,MaxRSSI
    parts = payload.split(",")
    counts = [_in_range(p, lambda n: 0 <= n <= 0xFFFFFFFF) for p in parts[:5]]
    if len(parts) != 7 or None in counts:
        return Unknown(line="DATA:STATS:" + payload, reason="bad_record")
    beacons, probes, deauths, data, eapol = (n or 0 for n in counts)
    # Before the first frame they hold whatever the firmware starts them at.
    weakest, strongest = (_in_range(p, _valid_rssi) for p in parts[5:])
    if not any(counts) or weakest is None or strongest is None or weakest > strongest:
        weakest = strongest = None
    return FrameCounts(beacons, probes, deauths, data, eapol, weakest, strongest)


_RECORDS: dict[str, Callable[[str], ParseResult]] = {
    "AP": _parse_ap_record,
    "STA": _parse_sta_record,
    "BT": _parse_bt_record,
    "BEACON": partial(_parse_ap_record, kind="BEACON"),
    "PROBE": _parse_probe_record,
    "DEAUTH": _parse_disconnect_record,
    "PWN": _parse_pwnagotchi_record,
    "PINE": _parse_pineapple_record,
    "FLOCK": _parse_flock_record,
    "FLOCKSIG": _parse_flock_signature_record,
    "META": _parse_meta_record,
    "NYANBOX": _parse_nyanbox_record,
    "BISCUIT": _parse_biscuit_record,
    "FINDMY": _parse_tracker_record,
    "IBEACON": _parse_ibeacon_record,
    "STATS": _parse_counts_record,
}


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
