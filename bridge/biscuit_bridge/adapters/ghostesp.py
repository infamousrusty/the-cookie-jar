"""GhostESP adapter (DEV-02). Design and research: ``docs/devices/ghostesp.md``.

GhostESP has a command made for programs, ``wdstream``: one record a line, every field
named, the names of networks and devices in hexadecimal. Networks and Bluetooth come from
that. Wi-Fi clients it does not have, so for those the adapter reads what ``scansta``
prints for a person: five lines for each client, once in a scan, without a signal. Every
other line of the console is ignored.

It covers the ESP32, S3, C3, C5 (with 5 GHz) and C6. Written from the firmware's source
at ``v2.2.2``, and the same at ``v2.2.3-pre4``; not yet compared with a real board.

**Bluetooth addresses come back to front.** The firmware prints the six bytes in the
order in which its Bluetooth library keeps them, last one first. Wi-Fi addresses are
printed the usual way. The adapter turns the former around.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import ClassVar

from ..platform.adapter import DecodeContext, FirmwareInfo
from ..platform.envelope import Envelope
from ..platform.errors import CommandError
from .console import address, name, plain
from .events import event, observation

ADAPTER_NAME = "ghostesp"

# First, before every start: a second one is refused while another runs. ``stop`` ends
# whatever runs, and ``wdstream stop`` says in the stream's own words that nothing does.
# With nothing running neither does anything. The firmware carries out one line after the
# other.
_STOP = "stop\nwdstream stop\n"
_START: dict[str, str] = {
    "wifi.scan.ap": "wdstream start -wifi -ch auto\n",
    "ble.scan": "wdstream start -ble\n",
    "wifi.scan.sta": "scansta\n",
}
DECLARED: frozenset[str] = frozenset(_START)

_VERSION = re.compile(r"(?:^|\s)(Ghost\s?ESP\S*) (v?\d+\.\d+[\w.\-]*)(?: \(([\w .\-]{1,40})\))?$")

# A record may follow the prompt on the same line. It is never within a record, so
# what comes before has to be short: no text that a device chose can hold a record,
# because it takes over a hundred characters and names have at most 32 bytes.
_RECORD = re.compile(r"^.{0,120}?\bWD:([A-Z]{2,10})((?: [a-z_]+=\S*)*)$")

_AUTH: dict[str, str | None] = {
    "OPEN": "Open",
    "WEP": "WEP",
    "WPA": "WPA",
    "WPA2": "WPA2",
    "WPA3": "WPA3",
    "WPA2_WPA3": "WPA2/WPA3",
    "UNKNOWN": None,
}
# The lines about one client, in their order. The prompt can stand before the first. The
# name of its network is on a line of its own and is not read: anybody can choose one.
_CLIENT = re.compile(r"(?:.{0,120}\s)?Station: ([0-9A-Fa-f:]{17}),")
_CLIENT_NETWORK = re.compile(r"AP BSSID: ([0-9A-Fa-f:]{17}),")
_CLIENT_MORE = re.compile(r"(?:STA Vendor|Associated AP): .*,")
_CLIENTS_BEGIN = "Started Station Scan (Channel Hopping Enabled)..."
_HEX_NAME = re.compile(r"(?:[0-9a-f]{2}){0,32}")
_COMPANY = re.compile(r"[0-9A-F]{4}")
_WHOLE = re.compile(r"-?\d{1,10}")
# What the firmware says went wrong, as far as it is known. Anything else is not
# passed on in its own words.
_ERRORS = frozenset(
    {
        "already_running",
        "bad_interval",
        "bad_channel",
        "bad_arg",
        "bad_subcommand",
        "missing_interval",
        "ble_unsupported",
        "dual_unsupported",
        "psram_required",
        "task_create_failed",
        "scan",
        "scan_count",
        "scan_records",
        "alloc",
        "ble_register",
        "ble_start",
        "wifi_start",
        "stop",
    }
)
_REASONS = frozenset({"stop", "error"})

Fields = dict[str, str]


class GhostEspAdapter:
    """Translate GhostESP's stream to the platform contracts, and three scans to it."""

    name: ClassVar[str] = ADAPTER_NAME

    def __init__(self) -> None:
        # The client whose lines are being read.
        self._client: str | None = None

    # -- identity and capabilities --------------------------------------------

    def identify_request(self) -> bytes | None:
        # The empty line ends whatever half a command is waiting at the prompt.
        return b"\nversion\n"

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        for line in lines:
            if (match := _VERSION.search(plain(line))) is not None:
                return FirmwareInfo(
                    adapter=ADAPTER_NAME,
                    firmware="GhostESP",
                    version=match[2].removeprefix("v"),
                    board=match[3],
                )
        return None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        return DECLARED

    def probe_request(self) -> bytes | None:
        # Earlier versions have no ``wdstream``, and only the answer tells.
        return b"wdstream status\n"

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        answered = any(record is not None and record[0] == "STATUS" for record in map(_read, probe))
        return DECLARED if answered else frozenset()

    # -- encode ----------------------------------------------------------------

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        if capability not in DECLARED:
            raise CommandError("not_offered", capability)
        for param in args:
            raise CommandError("unknown_param", param)
        return (_STOP + _START[capability]).encode()

    def encode_stop(self) -> bytes:
        return _STOP.encode()

    # -- decode ----------------------------------------------------------------

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        record = _read(line)
        if record is None:
            return self._person(plain(line), ctx)
        decode = _DECODERS.get(record[0])
        return [] if decode is None else decode(record[1], ctx)

    def _person(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        """What ``scansta`` prints. Only lines that follow each other make a client."""
        client, self._client = self._client, None
        if line == _CLIENTS_BEGIN:
            return [event(ctx, "status", {"scan": "running"})]
        if (first := _CLIENT.fullmatch(line)) is not None:
            self._client = address(first[1])
        elif client is not None and _CLIENT_MORE.fullmatch(line):
            self._client = client
        elif client is not None and (last := _CLIENT_NETWORK.fullmatch(line)) is not None:
            network = address(last[1])
            return observation(ctx, "wifi_sta", client, raw=f"bssid={network}") if network else []
        return []


def _read(line: str) -> tuple[str, Fields] | None:
    """The kind of a record and its fields; ``None`` for any other line."""
    if (match := _RECORD.match(plain(line))) is None:
        return None
    pairs = [field.partition("=")[::2] for field in match[2].split()]
    fields = dict(pairs)
    # A field that is there twice: one of the two is wrong, and which one is not known.
    return (match[1], fields) if len(fields) == len(pairs) else None


def _number(text: str | None) -> int | None:
    return int(text) if text is not None and _WHOLE.fullmatch(text) else None


def _said(text: str | None) -> str | None:
    """A name that was sent in hexadecimal. Raises ``KeyError`` when it was not."""
    if text is None or _HEX_NAME.fullmatch(text) is None:
        raise KeyError("name")
    return name(bytes.fromhex(text).decode("utf-8", "replace"))


def _access_point(fields: Fields, ctx: DecodeContext) -> Sequence[Envelope]:
    try:
        bssid, ssid = address(fields["bssid"]), _said(fields["ssid_hex"])
        rssi, channel = _number(fields["rssi"]), _number(fields["ch"])
        security = _AUTH.get(fields["auth"])
    except KeyError:
        return []
    if bssid is None or rssi is None or channel is None:
        return []
    return observation(
        ctx, "wifi_ap", bssid, ssid=ssid, rssi=rssi, channel=channel, security=security
    )


def _bluetooth(fields: Fields, ctx: DecodeContext) -> Sequence[Envelope]:
    try:
        reversed_, called = address(fields["mac"]), _said(fields["name_hex"])
        rssi, company = _number(fields["rssi"]), fields["mfg"]
    except KeyError:
        return []
    if reversed_ is None or rssi is None:
        return []
    return observation(
        ctx,
        "ble",
        ":".join(reversed(reversed_.split(":"))),
        name=called,
        rssi=rssi,
        raw=f"company={company}" if _COMPANY.fullmatch(company) else None,
    )


def _begin(fields: Fields, ctx: DecodeContext) -> Sequence[Envelope]:
    return [event(ctx, "status", {"scan": "running"})]


def _status(fields: Fields, ctx: DecodeContext) -> Sequence[Envelope]:
    # While it streams, the firmware sends one after each channel, without ``running``.
    return [
        event(
            ctx,
            "status",
            {
                "scan": "idle" if fields.get("running") == "0" else "running",
                "access_points": _number(fields.get("aps")),
                "bluetooth": _number(fields.get("bles")),
                "channel": _number(fields.get("ch")) or None,
            },
        )
    ]


def _error(fields: Fields, ctx: DecodeContext) -> Sequence[Envelope]:
    code = fields.get("error") or fields.get("op") or ""
    return [event(ctx, "error", {"error": code if code in _ERRORS else "unknown"})]


def _end(fields: Fields, ctx: DecodeContext) -> Sequence[Envelope]:
    reason = fields.get("reason", "")
    return [
        event(
            ctx, "status", {"scan": "idle", "reason": reason if reason in _REASONS else "unknown"}
        )
    ]


_DECODERS: dict[str, Callable[[Fields, DecodeContext], Sequence[Envelope]]] = {
    "AP": _access_point,
    "BLE": _bluetooth,
    "BEGIN": _begin,
    "STATUS": _status,
    "ERROR": _error,
    "END": _end,
}
