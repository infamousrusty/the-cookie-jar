"""An RTL-SDR stick on another machine, behind the program ``rtl_tcp``.

The program has one client at a time and starts to deliver as soon as somebody calls.
When a client has gone, it takes five seconds until it greets the next one. So a search
does not call: the addresses in ``SDR_RTLTCP`` count as radios that are there, and
whether that is so turns out when one is opened::

    192.0.2.5:1234; [2001:db8::5]:1234; attic.example:1234

It answers no command. So whether a setting was made, and when, is not known.
Nothing encrypts what crosses the network.
"""

from __future__ import annotations

import re
import socket
import struct
import time
from collections.abc import Mapping
from typing import Final

import msgspec

from ..contracts import (
    FoundRadio,
    GainRange,
    GainUnit,
    LockReport,
    Operation,
    RetuneBoundary,
    Transport,
    now,
)
from ..hardware import rtl2832u
from .base import Block, Driver, OpenRadio, RadioError

NAME: Final = "rtltcp"
_ADDRESS: Final = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+):(\d{1,5})\Z")

#: ``RTL0``, the tuner, the number of its gains.
_GREETING: Final = struct.Struct(">4sII")
_COMMAND: Final = struct.Struct(">BI")
#: The commands that are used. The others include one that feeds a device through the
#: aerial socket.
_FREQUENCY, _RATE, _GAIN_MODE, _GAIN, _CORRECTION, _AGC, _GAIN_BY_INDEX = 1, 2, 3, 4, 5, 8, 13

_CONNECT_S: Final = 3.0
#: Longer than the program needs to notice that the last client is gone.
_GREETING_S: Final = 7.0
_BLOCK_S: Final = 0.02
#: How much may wait in our end of the connection, in bytes.
_ROOM: Final = 1 << 20
#: What waits in the program and on the way when the frequency changes, nobody can see.
_UNKNOWN_S: Final = 0.5


def addresses(text: str) -> tuple[str, ...]:
    """The addresses in ``SDR_RTLTCP``, or ``ValueError``."""
    found = tuple(dict.fromkeys(a.strip(" ") for a in text.split(";") if a.strip(" ")))
    for address in found:
        match = _ADDRESS.match(address)
        if match is None or not 0 < int(match[2]) < 65536 or len(address) > 80:
            raise ValueError(f"SDR_RTLTCP: not an address with a port: {address}")
    return found


def create(environment: Mapping[str, str]) -> Driver:
    return RtlTcpDriver(addresses(environment.get("SDR_RTLTCP", "")))


class RtlTcpDriver(Driver):
    """The listed addresses."""

    name = NAME

    def __init__(self, listed: tuple[str, ...]) -> None:
        self._listed = listed

    def find(self) -> list[FoundRadio]:
        return [
            FoundRadio(
                transport=Transport.NETWORK,
                product="rtl_tcp",
                place=address,
                drivers=(NAME,),
                model="RTL-SDR stick behind rtl_tcp",
            )
            for address in self._listed
        ]

    def open(self, radio: FoundRadio, device_id: str) -> OpenRadio:
        match = _ADDRESS.match(radio.place)
        if match is None or radio.place not in self._listed:
            raise RadioError("radio_lost", "it is not in SDR_RTLTCP any more")
        try:
            connection = socket.create_connection(
                (match[1].strip("[]"), int(match[2])), timeout=_CONNECT_S
            )
        except OSError as exc:
            raise RadioError("radio_lost", f"nobody answers: {exc}") from None
        try:
            greeting = _greeting(connection, time.monotonic() + _GREETING_S)
            return RtlTcp(connection, greeting, device_id)
        except BaseException:
            connection.close()
            raise


def _greeting(connection: socket.socket, end: float) -> tuple[int, int]:
    """The number of the tuner and of its gains."""
    said = b""
    try:
        while len(said) < _GREETING.size:
            connection.settimeout(max(0.001, end - time.monotonic()))
            more = connection.recv(_GREETING.size - len(said))
            if not more:
                raise RadioError("radio_lost", "it hangs up")
            said += more
    except TimeoutError:
        # The next caller hears nothing until the present one is gone.
        raise RadioError("radio_busy", "it does not greet; perhaps it has a client") from None
    except OSError as exc:
        raise RadioError("radio_lost", str(exc)) from None
    word, tuner, gains = _GREETING.unpack(said)
    if word != b"RTL0" or tuner not in rtl2832u.TUNERS or gains > 256:
        raise RadioError("radio_failed", "this is not rtl_tcp, or its tuner is not known")
    return tuner, gains


class RtlTcp(OpenRadio):
    """An open connection."""

    silence_s = 3.0

    def __init__(
        self, connection: socket.socket, greeting: tuple[int, int], device_id: str
    ) -> None:
        self._connection = connection
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, _ROOM)
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        number, count = greeting
        tuner = rtl2832u.TUNERS[number]
        known = tuner.name in ("R820T", "R828D") and count == len(rtl2832u.R820T_GAINS)
        #: Without a list of the values, a gain is a place in a list that we do not know.
        self._in_decibels = known
        values = rtl2832u.R820T_GAINS if known else tuple(float(i) for i in range(count))
        here = rtl2832u.stick(tuner, values, device_id, now())
        limits = (
            here.limitations[0],
            "Does not say whether a setting was made, or whether the tuner holds a frequency.",
            "Its samples cross the network, and nothing encrypts them.",
        )
        self.capabilities = msgspec.structs.replace(
            here,
            transport=Transport.NETWORK,
            gain=GainRange(
                unit=GainUnit.DB if known else GainUnit.INDEX, values=values, automatic=True
            )
            if here.offers(Operation.SET_GAIN)
            else None,
            lock_report=LockReport.UNKNOWN,
            retune_boundary=RetuneBoundary.UNKNOWN,
            retune_guard_s=_UNKNOWN_S,
            limitations=limits,
        )
        self._rate = 0
        self._half = b""
        self._not_before = 0.0
        self._tell(_AGC, 0)

    # --- settings ---

    def _tell(self, command: int, value: int) -> None:
        try:
            self._connection.settimeout(1.0)
            self._connection.sendall(_COMMAND.pack(command, value % 2**32))
        except OSError as exc:
            raise RadioError("radio_lost", str(exc)) from None

    def set_sample_rate(self, samples_per_s: int) -> None:
        self._tell(_RATE, samples_per_s)
        self._rate = samples_per_s

    def set_frequency(self, hertz: int) -> None:
        self._tell(_FREQUENCY, hertz)

    def set_gain(self, value: float | None) -> None:
        self._tell(_GAIN_MODE, int(value is not None))
        if value is not None and self._in_decibels:
            self._tell(_GAIN, round(value * 10))
        elif value is not None:
            self._tell(_GAIN_BY_INDEX, round(value))

    def set_correction(self, ppm: float) -> None:
        self._tell(_CORRECTION, round(ppm))

    # --- samples ---

    def start(self) -> None:
        """The program has begun already, when we called."""

    def _receive(self, longest: int, patience_s: float) -> bytes:
        """Whole samples, or nothing if none came in this time."""
        try:
            self._connection.settimeout(patience_s)
            data = self._half + self._connection.recv(longest)
        except (TimeoutError, BlockingIOError):
            return b""
        except OSError as exc:
            raise RadioError("radio_lost", str(exc)) from None
        if len(data) == len(self._half):
            raise RadioError("radio_lost", "it has hung up")
        whole = len(data) - len(data) % 2
        self._half = data[whole:]
        return data[:whole]

    def read(self, patience_s: float) -> Block | None:
        end = time.monotonic() + patience_s
        wanted = max(2048, int(self._rate * _BLOCK_S) * 2)
        parts: list[bytes] = []
        have = 0
        while have < wanted and (left := end - time.monotonic()) > 0:
            part = self._receive(wanted - have, left)
            if time.monotonic() - len(part) / 2 / self._rate >= self._not_before:
                parts.append(part)
                have += len(part)
        if not have:
            return None
        data = b"".join(parts)
        return Block(
            data=data,
            samples=have // 2,
            start_us=time.time_ns() // 1000 - have * 500_000 // self._rate,
            overload=data.count(0) + data.count(255) > rtl2832u.OVERLOAD * have,
        )

    def discard(self) -> None:
        until = time.monotonic() + _UNKNOWN_S
        while time.monotonic() < until and self._receive(_ROOM, 0.0):
            pass
        self._not_before = until

    def stop(self) -> None:
        """It cannot be told to pause. What comes until the next start is thrown away."""

    def close(self) -> None:
        self._connection.close()
