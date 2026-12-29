"""A debug log for a limited time, with nothing personal in it (ADR-0084).

To find out why a board or a gateway does not do what it should, somebody has to see what went
to and fro. The app's ordinary log says little of that, and is on the disk and in backups. So
an administrator can switch this one on, for an hour at most, and save it as a file.

* **In memory only.** It is off after a restart, holds a limited amount, and is gone an hour
  after it ended. What it gathers does not reach the ordinary log.
* **What is not known to be harmless is replaced** (as in ADR-0027). A message of the app
  consists of words from its source and of what is filled in. The words are shown. Of the rest
  only numbers, the app's own ids, the names of errors and what the code marks as
  :class:`Said` are: everything else becomes its length. A line of a device is shown by its
  shape (:func:`shape`). An error is shown by its kind and place, because its text can hold a
  name or an address.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import deque
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from traceback import extract_tb
from typing import Any, Final

from . import __version__
from .capture.redact import _mask as mask

LONGEST_S: Final = 3600
MAX_BYTES: Final = 4 * 1024 * 1024
#: How long a finished log can still be saved.
KEPT_S: Final = 3600.0
_LONGEST_LINE: Final = 400
_MOST_FRAMES: Final = 12

#: Everything below here writes into it.
ROOT: Final = "biscuit_bridge"

# The app's own names for devices and machines. They are random and mean nothing elsewhere.
_OWN_ID: Final = re.compile(r"[a-z]{1,4}_[0-9A-HJKMNP-TV-Za-z]{26}")

# The words that the firmwares themselves print around what they heard. A network that is
# called like one of them is not recognised as a name by it.
_PRINTED: Final = """
GhostESP Marauder MARAUDER Evil Cardputer Bruce ESP32 WD AP BLE BT STATUS BEGIN END ERROR
CLIENT STA SCAN RUN JSON on off fw year running type wifi ble interval channel auto aps
bles scans ch uptime reason stop error already_running ts bssid ssid_hex rssi auth hidden
mac name_hex mfg adv SSID BSSID Channel Signal Security MAC Station Associated Vendor
Unknown unknown command Command not found protocol tx protocolinfo status success code OK
firmware capabilities version Build received power lqi time inMenu op true false null state
scan_wifi sniffbt scanall scansta stopscan sniffbeacon sniffprobe Starting Stopping Started
Stopped Scan Station WiFi Wifi Completed Near Network Info dBm wdstream start ghost OPEN WEP
WPA WPA2 WPA3 WPA2_WPA3 esp32 esp32c5 esp32c6 esp32s2 esp32s3
"""
_WORDS: Final = frozenset(_PRINTED.split())
_PIECE: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[^A-Za-z_]+")


_VERSION: Final = re.compile(r"v?\d{1,2}\.\d{1,3}(?:\.\d{1,3})?")


class Said(str):
    """Text that this app itself has chosen, such as a reason out of a fixed list. Never what a
    device, a person or another machine wrote."""

    __slots__ = ()


def shape(line: str) -> Said:
    """What a line of a device looks like: the firmware's own words, and for the rest an ``x``
    for each letter and a ``0`` for each digit."""
    shown = "".join(
        piece if piece in _WORDS else mask(piece) for piece in _PIECE.findall(line[:_LONGEST_LINE])
    )
    return Said(shown + (f" … ({len(line)} characters)" if len(line) > _LONGEST_LINE else ""))


def version(text: str | None) -> Said:
    """The number of a firmware's version, which most faults depend on. Anything that is not
    clearly one is shown by its shape, like four numbers, which are an address."""
    return Said(text) if text and _VERSION.fullmatch(text) else shape(text or "-")


def _errors(kind: type[BaseException] = BaseException) -> Iterable[str]:
    yield kind.__name__
    for one in type.__subclasses__(kind):
        yield from _errors(one)


class _Harmless:
    """What may be filled into a message."""

    def __init__(self) -> None:
        self._errors: frozenset[str] = frozenset()

    def __call__(self, value: object) -> object:
        if value is None or isinstance(value, bool | int | float | Said):
            return value
        if isinstance(value, Enum):
            return str(value.value)
        if isinstance(value, BaseException):
            return type(value).__name__
        if isinstance(value, str):
            if _OWN_ID.fullmatch(value) or self._is_an_error(value):
                return value
            return f"<{len(value)} characters>"
        return f"<{type(value).__name__}>"

    def _is_an_error(self, word: str) -> bool:
        if not (word.isidentifier() and word[0].isupper()):
            return False
        if word not in self._errors:
            self._errors = frozenset(_errors())  # one of a library that was loaded later
        return word in self._errors


class DebugLog(logging.Handler):
    """The log and its switch. Off to begin with."""

    def __init__(
        self,
        facts: Callable[[], Iterable[str]] = tuple,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_bytes: int = MAX_BYTES,
    ) -> None:
        super().__init__(logging.DEBUG)
        self._facts = facts
        self._clock = clock
        self._max_bytes = max_bytes
        self._harmless = _Harmless()
        self._lines: deque[bytes] = deque()
        self._bytes = 0
        self._left_out = 0
        self._on = False
        self._until = 0.0
        self._ended_at = 0.0
        self._level = logging.NOTSET
        self._timer: asyncio.TimerHandle | None = None

    # -- the switch --------------------------------------------------------------

    def switch_on(self, seconds: int) -> None:
        """Begin anew, for ``seconds``. Whatever was gathered before is gone."""
        if not 0 < seconds <= LONGEST_S:
            raise ValueError("seconds")
        self.switch_off()
        self.clear()
        logger = logging.getLogger(ROOT)
        self._level = logger.level
        self._until = self._clock() + seconds
        self._on = True
        self._timer = asyncio.get_running_loop().call_later(seconds, self.switch_off)
        logger.addHandler(self)
        logger.setLevel(logging.DEBUG)
        self._tell_facts()

    def switch_off(self) -> None:
        """What was gathered stays for a while."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._on:
            return
        self._tell_facts()
        logger = logging.getLogger(ROOT)
        logger.removeHandler(self)
        logger.setLevel(self._level)
        self._on = False
        self._ended_at = self._clock()

    def clear(self) -> None:
        with self._locked():
            self._lines.clear()
            self._bytes = self._left_out = 0

    def status(self) -> dict[str, Any]:
        self._expire()
        return {
            "on": self._on,
            "seconds_left": max(0, round(self._until - self._clock())) if self._on else None,
            "lines": len(self._lines),
            "bytes": self._bytes,
            # The oldest ones, which had to make room.
            "left_out": self._left_out,
            "longest": LONGEST_S,
        }

    def file(self) -> bytes:
        """Everything, for somebody to save. Empty when there is nothing."""
        self._expire()
        if self._on:
            self._tell_facts()
        with self._locked():
            if not self._lines:
                return b""
            head = (
                f"The Cookie Jar {__version__}, debug log. Times are UTC. Names, addresses and "
                f"other text from outside are replaced.\n{self._left_out} older lines were left "
                f"out.\n\n"
            )
            return head.encode() + b"".join(self._lines)

    def _expire(self) -> None:
        if not self._on and self._lines and self._clock() - self._ended_at > KEPT_S:
            self.clear()

    def _tell_facts(self) -> None:
        try:
            facts = list(self._facts())
        except Exception as exc:
            facts = [f"they could not be gathered ({type(exc).__name__})"]
        for fact in facts:
            self._add("FACT", "now", fact)

    # -- what is written ---------------------------------------------------------

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self._text(record)
        except Exception:
            text = "a message that could not be shown"
        self._add(record.levelname, record.name.removeprefix(ROOT + "."), text)

    def _text(self, record: logging.LogRecord) -> str:
        # The template is from the source: test_debug_log.py sees to it that nobody builds one.
        text = record.msg if isinstance(record.msg, str) else "<not a text>"
        args = record.args
        if isinstance(args, tuple) and args:
            text = text % tuple(map(self._harmless, args))
        elif args:
            text = "<a message with named parts>"
        if record.exc_info and record.exc_info[0] is not None:
            frames = extract_tb(record.exc_info[2])[-_MOST_FRAMES:]
            places = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames))
            text += f" [{record.exc_info[0].__name__} at {places}]"
        return text

    def _add(self, level: str, where: str, text: str) -> None:
        now = datetime.now(UTC).isoformat(timespec="milliseconds")[11:23]
        # One line each, whatever is in it.
        line = f"{now} {level:<7} {where}: {' '.join(text.splitlines())}\n".encode(
            "utf-8", "replace"
        )
        with self._locked():
            self._lines.append(line)
            self._bytes += len(line)
            while self._bytes > self._max_bytes:
                self._bytes -= len(self._lines.popleft())
                self._left_out += 1

    def _locked(self) -> Any:
        if self.lock is None:  # logging makes one for every handler
            raise RuntimeError("a handler without its lock")
        return self.lock
