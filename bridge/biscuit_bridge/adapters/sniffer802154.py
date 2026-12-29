"""Adapter for sniffers that print Nordic's 802.15.4 lines (DEV-07, DEV-08).

Design and research: ``docs/devices/nrf52840.md`` and ``docs/devices/esp32-c6-h2.md``.
One dialect, two firmwares: Nordic's sample ``802154_sniffer`` on an nRF52840, and this
project's ``firmware/sniffer802154`` on an ESP32-C6, C5 or H2. Both only receive.

A device hears one channel at a time. Without a chosen channel the adapter moves it
through all sixteen. A frame does not say on which channel it was heard, so the device
is asked for its channel after each move, and frames count for the one it last named.

**Signal strength.** Nordic's sample printed another scale up to nRF Connect SDK 2.7
(which is the one that supports the nRF52840 dongle): the standard's, where 0 is
-174 dBm, squeezed into a signed byte. The two do not overlap for any signal that the
radio can receive, so the first line from the older one gives it away.

Written from the firmware's source; not yet compared with a real board.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import ClassVar

from ..ieee802154 import CHECKSUM_BYTES, MAX_FRAME_BYTES, sender
from ..platform.adapter import DecodeContext, FirmwareInfo, Step
from ..platform.details import Ieee802154Detail
from ..platform.envelope import Envelope
from ..platform.errors import CommandError
from .console import plain
from .events import event, observation

ADAPTER_NAME = "sniffer802154"

CAPABILITY = "ieee802154.scan"
DECLARED: frozenset[str] = frozenset({CAPABILITY})

FIRST_CHANNEL, LAST_CHANNEL = 11, 26
CHANNELS = range(FIRST_CHANNEL, LAST_CHANNEL + 1)
# Long enough for the devices of a network to be heard, most of which speak every few
# seconds, and short enough for a round to take little more than a minute.
DWELL_S = 5.0

_EOL = "\r\n"
_FRAME = re.compile(
    rf"received: ((?:[0-9a-fA-F]{{2}}){{{CHECKSUM_BYTES + 1},{MAX_FRAME_BYTES}}})"
    r" power: (-?\d{1,3}) lqi: (\d{1,3}) time: \d{1,20}"
)
_CHANNEL = re.compile(r"1[1-9]|2[0-6]")
_OWN_VERSION = re.compile(r"cookiejar-sniffer802154 (\d+\.\d+\.\d+)(?: \((esp32\w{1,4})\))?")
# How Zephyr's shell answers a word that it does not know.
_ZEPHYR = "version: command not found"

# No 802.15.4 radio receives anything below this, or prints a signal above that.
_WEAKEST_DBM = -101
_STRONGEST_DBM = 20
_SCALE_ZERO_DBM = -174


class Sniffer802154Adapter:
    """Translate the sniffer's lines to the platform contracts, and one scan to it.

    Remembers the channel and the scale, so one instance belongs to one device.
    """

    name: ClassVar[str] = ADAPTER_NAME

    def __init__(self) -> None:
        self._old_scale = False
        self.reset()

    def reset(self) -> None:
        self._channel: int | None = None  # what the device last said
        self._hopping = False
        self._next = 0
        self._moved_at: float | None = None

    # -- identity and capabilities --------------------------------------------

    def identify_request(self) -> bytes | None:
        # ``sleep`` ends reception, so that the answers are not lost among frames.
        return _lines("", "shell echo off", "sleep", "version", "channel")

    def parse_identity(self, lines: Sequence[str]) -> FirmwareInfo | None:
        said = [plain(line) for line in lines]
        # Only a sniffer answers ``channel`` with one of these numbers.
        if not any(_CHANNEL.fullmatch(line) for line in said):
            return None
        for line in said:
            if (own := _OWN_VERSION.fullmatch(line)) is not None:
                return FirmwareInfo(
                    adapter=ADAPTER_NAME,
                    firmware="Cookie Jar 802.15.4 sniffer",
                    version=own[1],
                    board=own[2],
                )
        if _ZEPHYR in said:
            return FirmwareInfo(adapter=ADAPTER_NAME, firmware="nRF Sniffer for 802.15.4")
        return None

    def declared_capabilities(self, fw: FirmwareInfo) -> frozenset[str]:
        return DECLARED

    def probe_request(self) -> bytes | None:
        return None

    def verified_capabilities(self, fw: FirmwareInfo, probe: Sequence[str]) -> frozenset[str]:
        return DECLARED

    # -- encode ----------------------------------------------------------------

    def encode(self, capability: str, args: Mapping[str, str]) -> bytes:
        if capability != CAPABILITY:
            raise CommandError("not_offered", capability)
        for param in args:
            if param != "channel":
                raise CommandError("unknown_param", param)
        chosen = args.get("channel") or None
        if chosen is not None and _CHANNEL.fullmatch(chosen) is None:
            raise CommandError("bad_value", "channel must be 11 to 26")
        self.reset()
        self._hopping = chosen is None
        return self._listen_on(CHANNELS[0] if chosen is None else int(chosen))

    def encode_stop(self) -> bytes:
        self.reset()
        return _lines("sleep")

    def due(self, now: float, ctx: DecodeContext) -> Step:
        if not self._hopping:
            return Step()
        if self._moved_at is None:
            self._moved_at = now
            return Step()
        if now - self._moved_at < DWELL_S:
            return Step()
        self._moved_at = now
        self._next = (self._next + 1) % len(CHANNELS)
        return Step(writes=[self._listen_on(CHANNELS[self._next])])

    @staticmethod
    def _listen_on(channel: int) -> bytes:
        return _lines("sleep", f"channel {channel}", "channel", "receive")

    # -- decode ----------------------------------------------------------------

    def decode(self, line: str, ctx: DecodeContext) -> Sequence[Envelope]:
        text = plain(line)
        if _CHANNEL.fullmatch(text) is not None:
            self._channel = int(text)
            return [event(ctx, "status", {"scan": "running", "channel": self._channel})]
        if (match := _FRAME.fullmatch(text)) is None:
            return []
        heard = sender(bytes.fromhex(match[1])[:-CHECKSUM_BYTES])
        if heard is None or (quality := int(match[3])) > 255:
            return []
        channel = self._channel
        return observation(
            ctx,
            "ieee802154",
            heard.id,
            rssi=self._dbm(int(match[2])),
            channel=channel,
            frequency_mhz=None if channel is None else 2405 + 5 * (channel - FIRST_CHANNEL),
            detail=Ieee802154Detail(
                scope=heard.scope,
                frame_type=heard.frame_type,
                pan_id=heard.pan_id,
                link_quality=quality,
                secured=heard.secured,
            ),
        )

    def _dbm(self, printed: int) -> int | None:
        if not -128 <= printed <= 127:
            return None
        if not _WEAKEST_DBM <= printed <= _STRONGEST_DBM:
            self._old_scale = True
        return (printed & 0xFF) + _SCALE_ZERO_DBM if self._old_scale else printed


def _lines(*commands: str) -> bytes:
    return "".join(command + _EOL for command in commands).encode()
