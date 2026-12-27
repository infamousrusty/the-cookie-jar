"""Evil-M5 adapter (DEV-04). Design and research: ``docs/devices/evil-m5.md``.

Version 2 of Evil-M5 has a serial console, and this adapter uses six commands of it: it
starts the Wi-Fi scan of the device's own menu, waits until the device is back at the
menu, and then asks for each network by its number until there is no further one.

The console also starts attacks and prints captured passwords. Nothing here can send
such a command: the words below are all there are.

A network's name can hold a line break and so forge lines of an answer. An answer
counts only when its lines are exactly the ones expected, in their order, and a forged
one always leaves lines over.

Written from the firmware's source of 21 December 2026 (v2.0.0); not yet compared with a
real device.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import ClassVar

from ..platform.adapter import DecodeContext, FirmwareInfo, Step
from ..platform.envelope import Envelope
from ..platform.errors import CommandError
from .console import address, name, plain
from .events import event, observation

ADAPTER_NAME = "evil_m5"

CAPABILITY = "wifi.scan.ap"
DECLARED: frozenset[str] = frozenset({CAPABILITY})

# The device gives itself 6 s, or 13 s where it has 5 GHz, and shows the result for 1.5 s.
SCAN_TIMEOUT_S = 25.0
ANSWER_TIMEOUT_S = 4.0
POLL_S = 1.0
# More networks than any scan returns. A device that never says "no more" ends here.
MAX_NETWORKS = 100

_IDENTITY = re.compile(r"Evil-Cardputer V(\d+(?:\.\d+)*)\b.*")
_FIRST = "------Wifi-Info----"
_LAST = "-------------------"
_FIELDS = (
    re.compile(r"SSID:(?: (?P<ssid>.*))?"),
    re.compile(r"Channel: (?P<channel>\d{1,3})"),
    re.compile(r"Security: (?P<security>[\w/? -]{1,16})"),
    re.compile(r"Signal: (?P<rssi>-?\d{1,3}) dBm"),
    re.compile(r"MAC: (?P<bssid>[0-9A-F:]{17})"),
)
_NO_MORE = "detail_ssid: index out of range (run scan_wifi first)"
_UNNAMED = "N/A"  # what the device prints for a network that hides its name


class _At(StrEnum):
    IDLE = "idle"
    ASKING = "asking"  # is anybody using the device?
    SCANNING = "scanning"
    READING = "reading"


class EvilM5Adapter:
    """Translate one Wi-Fi scan to the console's conversation, and its answers back.

    One scan for each request: the device shows it on its screen, and may be in
    somebody's hands. Remembers where it is, so one instance belongs to one device.
    """

    name: ClassVar[str] = ADAPTER_NAME

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._at = _At.IDLE
        self._writes: list[bytes] = []
        self._deadline: float | None = None
        self._asked_at: float | None = None
        self._index = 0
        self._found = 0
        self._answer: list[str] | None = None

    # -- identity and capabilities --------------------------------------------

    def identify_request(self) -> bytes | None:
        # In JSON the answer to ``version`` does not name the firmware.
        return b"\njson off\nversion\n"

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        for line in lines:
            if (match := _IDENTITY.fullmatch(plain(line))) is not None:
                return FirmwareInfo(adapter=ADAPTER_NAME, firmware="Evil-M5", version=match[1])
        return None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        # Version 1 has some of the same commands and other answers.
        major = (fw.version or "0").split(".")[0]
        return DECLARED if major.isdecimal() and int(major) >= 2 else frozenset()

    def probe_request(self) -> bytes | None:
        return None

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        return self.declared_capabilities(fw)

    # -- encode ----------------------------------------------------------------

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        if capability != CAPABILITY:
            raise CommandError("not_offered", capability)
        for param in args:
            raise CommandError("unknown_param", param)
        if self._at is not _At.IDLE:
            raise CommandError("in_flight")
        self.reset()
        self._at = _At.ASKING
        return b"json on\nstate\n"

    def encode_stop(self) -> bytes:
        ours = self._at is _At.SCANNING
        self.reset()
        # ``home`` ends whatever runs on the device, so it is sent for our scan only.
        return b"home\njson off\n" if ours else b"json off\n"

    def due(self, now: float, ctx: DecodeContext) -> Step:
        if self._at is _At.IDLE and not self._writes:
            return Step()
        writes, self._writes = self._writes, []
        if self._at is _At.IDLE:
            return Step(writes=writes)
        if writes or self._deadline is None:
            limit = SCAN_TIMEOUT_S if self._at is _At.SCANNING else ANSWER_TIMEOUT_S
            self._deadline, self._asked_at = now + limit, now
            return Step(writes=writes)
        if now >= self._deadline:
            stop = self.encode_stop()
            return Step(writes=[stop], events=[event(ctx, "error", {"error": "timeout"})])
        if self._at is _At.SCANNING and now - (self._asked_at or 0.0) >= POLL_S:
            self._asked_at = now
            return Step(writes=[b"state\n"])
        return Step()

    # -- decode ----------------------------------------------------------------

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        text = plain(line)
        if self._at in (_At.ASKING, _At.SCANNING):
            return self._read_state(text, ctx)
        if self._at is _At.READING:
            return self._read_network(text, ctx)
        return []

    def _read_state(self, text: str, ctx: DecodeContext) -> Sequence[Envelope]:
        if (at_menu := _at_menu(text)) is None:
            return []
        if self._at is _At.ASKING:
            if not at_menu:
                self._finish()
                return [event(ctx, "error", {"error": "in_use"})]
            self._go(_At.SCANNING, b"scan_wifi\n")
            return [event(ctx, "status", {"scan": "running"})]
        if at_menu:
            self._go(_At.READING, b"json off\n", self._next())
        return []

    def _read_network(self, text: str, ctx: DecodeContext) -> Sequence[Envelope]:
        if text == _NO_MORE and self._answer is None:
            return self._done(ctx)
        if text == _FIRST:
            # A second one before the end was forged by a name: nothing of it counts.
            self._answer = [] if self._answer is None else [text] * (len(_FIELDS) + 1)
            return []
        if self._answer is None:
            return []
        if text != _LAST:
            self._answer.append(text)
            return []
        answer, self._answer = self._answer, None
        seen = _network(answer, ctx)
        self._found += len(seen)
        if self._index >= MAX_NETWORKS:
            return [*seen, *self._done(ctx)]
        self._go(_At.READING, self._next())
        return seen

    def _next(self) -> bytes:
        self._index += 1
        return f"detail_ssid {self._index - 1}\n".encode()

    def _go(self, at: _At, *writes: bytes) -> None:
        self._at = at
        self._writes = list(writes)
        self._deadline = None

    def _finish(self, *writes: bytes) -> None:
        self.reset()
        self._writes = list(writes) or [b"json off\n"]

    def _done(self, ctx: DecodeContext) -> Sequence[Envelope]:
        found = self._found
        self.reset()
        return [event(ctx, "status", {"scan": "idle", "access_points": found})]


def _at_menu(text: str) -> bool | None:
    """Whether the device shows its menu; ``None`` when the line does not say."""
    if not text.startswith("{"):
        return None
    try:
        state = json.loads(text)
    except (ValueError, RecursionError):
        return None
    at_menu = state.get("inMenu") if isinstance(state, dict) else None
    return at_menu if isinstance(at_menu, bool) else None


def _network(answer: Sequence[str], ctx: DecodeContext) -> list[Envelope]:
    if len(answer) != len(_FIELDS):
        return []
    said: dict[str, str | None] = {}
    for pattern, text in zip(_FIELDS, answer, strict=True):
        if (match := pattern.fullmatch(text)) is None:
            return []
        said |= match.groupdict()
    bssid = address(said["bssid"] or "")
    if bssid is None:
        return []
    ssid = said["ssid"] or ""
    security = said["security"]
    return observation(
        ctx,
        "wifi_ap",
        bssid,
        ssid=None if ssid == _UNNAMED else name(ssid),
        rssi=int(said["rssi"] or 0),
        channel=int(said["channel"] or 0),
        security=None if security == "?" else security,
    )
