"""What is said to a board, and what it answers (ESP-SDR, protocol version 6).

Every order is a line, and so is every answer. Written from the description of the protocol
in the documents of ESP-SDR (``docs/protocol.md``, ``docs/spectrum.md``, ``docs/iq-stream.md``).
There is no order that transmits.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from typing import Annotated, Any, Final, NamedTuple

import msgspec
from msgspec import Meta

from ...contracts import as_plain
from ...contracts.capabilities import Transport
from ...hardware import esp32
from ..base import RadioError
from .line import BAUDS, SerialLine

log = logging.getLogger(__name__)

PROTOCOL: Final = 6
#: The longest answer lists 64 kinds of spectra.
_LONGEST: Final = 8192
_ANSWER_S: Final = 5.0
#: A board that starts again needs two seconds. The radio may take ten to open.
_SYNC_S: Final = 1.0
_TRIES: Final = 6
_INFO: Final = re.compile(r"([0-9A-Z]{2,5})SDR (\d{1,4}) burst (\d{1,6})\Z")
_RATE_CODES: Final = {
    80_000_000: 0,
    40_000_000: 1,
    20_000_000: 2,
    10_000_000: 3,
    8_000_000: 4,
    4_000_000: 5,
    16_000_000: 6,
    32_000_000: 7,
    10_666_667: 8,
    6_400_000: 9,
}
#: What a number in an answer can be at most. Everything here is far below it.
_Number = Annotated[int, Meta(ge=0, le=2**31)]


class _Limits(msgspec.Struct):
    gain: tuple[_Number, _Number, Annotated[int, Meta(ge=1, le=256)]]
    rates: Annotated[tuple[_Number, ...], Meta(min_length=1, max_length=16)]
    bandwidth: tuple[_Number, _Number, _Number, _Number] | None = None


class _Spectra(msgspec.Struct):
    profiles: Annotated[tuple[tuple[Any, ...], ...], Meta(max_length=64)]
    continuous: bool = False
    #: The connections that carry them. Others get the same list, and then a refusal.
    transports: Annotated[tuple[str, ...], Meta(max_length=8)] = ("USB", "UART")


class _Version(msgspec.Struct):
    revision: str
    build_date: str = ""


class Profile(NamedTuple):
    """How the board has to be asked for one kind of spectrum."""

    rate_code: int
    stride: int
    units: int


class Known(NamedTuple):
    """A board, as it describes itself on this connection."""

    chip: esp32.Chip
    transport: Transport
    offers: esp32.Board
    firmware: str
    #: The narrowest and the widest filter in megahertz, if it can be set.
    bandwidth: tuple[int, int] | None
    #: By rate and size.
    profiles: dict[tuple[int, int], Profile]


def rate_code(samples_per_s: int) -> int:
    return _RATE_CODES[samples_per_s]


class Talk:
    """A conversation with one board: an order, and its answer. It must not be in the middle
    of something else."""

    def __init__(self, line: SerialLine) -> None:
        self.line = line
        #: The rate at which the board has answered.
        self._baud: int | None = None
        self._busy = False
        #: The settings that it was given, by the first word of each, in this order.
        self._settings: dict[str, str] = {}

    def tell(self, order: str) -> None:
        self.line.write(order.encode("ascii") + b"\n")

    def answer(self, patience_s: float = _ANSWER_S) -> str:
        raw = self.line.take_line(_LONGEST, time.monotonic() + patience_s)
        if raw is None:
            raise RadioError("no_answer", "the board does not answer")
        return raw.decode("ascii", "replace")

    def ask(self, order: str, word: str) -> str:
        """The answer to this order without its first word, which has to be that one."""
        self.tell(order)
        said = self.answer()
        first, _, rest = said.partition(" ")
        if first != word:
            raise refusal(said)
        return rest

    def do(self, order: str) -> None:
        """An order that is answered with OK."""
        self.ask(order, "OK")

    def set(self, word: str, value: str) -> None:
        """A setting. It is remembered, because a board that starts again has lost it."""
        self._settings[word] = value
        self.do(f"{word} {value}")

    def is_set(self, word: str) -> str | None:
        return self._settings.get(word)

    def find_again(self) -> None:
        """After something that was not understood. It may be that the board has started again,
        for example because its supply was too weak for a moment."""
        self.find()
        for word, value in self._settings.items():
            self.do(f"{word} {value}")

    def find(self) -> None:
        """Come to an understanding, whatever the board does now. It can be starting, or in the
        middle of a capture, and then its words are among other data. A fresh number that it
        says after us tells where that ends."""
        usual, other = BAUDS
        for attempt in range(_TRIES):
            baud = self._baud or (other if attempt % 3 == 2 else usual)
            self.line.set_baud(baud)
            word = f"SYNC {secrets.randbits(63)}"
            # Any line ends a capture, also an empty one, which does nothing else.
            self.tell("\n" + word)
            if self._hears(word.encode() + b"\n", time.monotonic() + _SYNC_S):
                self._baud = baud
                return
        if self._busy:
            raise RadioError("radio_busy", "somebody uses the board at its other port")
        raise RadioError("no_answer", "no board with ESP-SDR answers there")

    def _hears(self, word: bytes, end: float) -> bool:
        while True:
            waiting = self.line.peek(len(word), end)
            place = waiting.find(word)
            if place >= 0:
                self.line.drop(place + len(word))
                return True
            self._busy |= b"ERR busy\n" in waiting
            # The beginning of the word may be there already.
            before = len(waiting)
            self.line.drop(max(0, before - len(word) + 1))
            if time.monotonic() >= end:
                return False


def refusal(said: str) -> RadioError:
    """What a board means that does not do what it was told."""
    log.warning("the board answers: %s", as_plain(said, 80))
    if said == "ERR busy":
        return RadioError("radio_busy", "somebody uses the board at its other port")
    if said == "ERR gain":
        return RadioError("radio_failed", "the board could not set the gain")
    return RadioError("radio_failed", "the board refuses an order")


def _told[T](kind: type[T], text: str) -> T:
    try:
        return msgspec.json.decode(text, type=kind)
    except msgspec.DecodeError:
        raise RadioError("radio_failed", "the board describes itself in an unknown way") from None


def know(talk: Talk) -> Known:
    """Ask the board what it is and what it can do."""
    talk.tell("INFO")
    said = talk.answer()
    match = _INFO.match(said)
    if match is None:
        raise refusal(said)
    family, protocol, most = match[1], int(match[2]), int(match[3])
    chip = esp32.CHIPS.get("ESP32" if family == "ESP32" else f"ESP32-{family}")
    if protocol != PROTOCOL:
        raise RadioError(
            "radio_failed", f"its firmware speaks version {protocol}, and this driver {PROTOCOL}"
        )
    if chip is None:
        raise RadioError("radio_failed", "the chip of the board is not known here")
    flags = set(talk.ask("CAPS", "CAPS").split())
    if not {"RXLIMITS", "UARTBAUD"} <= flags:
        raise RadioError("radio_failed", "its firmware is too old for this driver")
    usb = talk.ask("TRANSPORT?", "TRANSPORT").startswith("USB")
    limits = _told(_Limits, talk.ask("LIMITS?", "LIMITS"))
    firmware = ""
    if "VERSION" in flags:
        version = _told(_Version, talk.ask("VERSION?", "VERSION"))
        state, _, changed = version.revision.partition("-")
        # A board can have a version that somebody has changed, and that is worth knowing.
        state = state[:12] + (f"-{changed[:8]}" if changed else "")
        firmware = as_plain(f"ESP-SDR {state} {version.build_date}".strip(), 80)
    profiles, spectra = {}, []
    if "SPECCAPS" in flags:
        there = _told(_Spectra, talk.ask("SPECINFO?", "SPECINFO"))
        here = ("USB" if usb else "UART") in there.transports
        for rate, code, size, stride, units, *more in _checked(there.profiles) if here else ():
            profiles[rate, size] = Profile(code, stride, units)
            spectra.append((rate, size, bool(more[0]) if more else there.continuous))
    lowest, highest, step = limits.gain
    gains = tuple(range(lowest, highest + 1, step))
    rates = tuple(rate for rate in limits.rates if rate in _RATE_CODES)
    if not rates or not gains or len(gains) > 256 or most < 256:
        raise RadioError("radio_failed", "the board says that it can do nothing")
    return Known(
        chip=chip,
        transport=Transport.USB if usb and chip.native_usb else Transport.SERIAL,
        offers=esp32.Board(
            longest_burst=min(most, 1 << 16), rates=rates, gains=gains, spectra=tuple(spectra)
        ),
        firmware=firmware,
        bandwidth=limits.bandwidth and limits.bandwidth[:2],
        profiles=profiles,
    )


def _checked(profiles: tuple[tuple[Any, ...], ...]) -> list[tuple[int, ...]]:
    """Those that this driver can ask for and show."""
    good = []
    for one in profiles:
        if len(one) in (5, 6) and all(isinstance(part, int) for part in one):
            rate, code, size, stride, units = one[:5]
            known = _RATE_CODES.get(rate) == code and size in (256, 512, 1024, 2048)
            if known and 1 <= stride <= 64 and 1 <= units <= 1000:
                good.append(one)
    return good
