"""An RTL-SDR stick for a virtual machine, over the protocol with which QEMU takes USB
devices from elsewhere (usbredir, https://www.spice-space.org/usbredir.html).

It is an RTL2832U with an R820T tuner. It keeps the registers that librtlsdr writes, so a
test can ask what the stick is really tuned to, and sends a carrier beside that frequency at
the pace of the rate that was set. ``sdr/tests/native/usb.c`` is the same stick below the
library; here the library, the kernel and the rights of the gateway's services are real.
"""

from __future__ import annotations

import math
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Final

CRYSTAL: Final = 28_800_000
TUNER: Final = 0x34
#: The carrier is this part of the sample rate above the centre.
BESIDE: Final = 1 / 16

HELLO, CONNECT, INTERFACES, ENDPOINTS = 0, 1, 4, 5
SET_CONFIGURATION, GET_CONFIGURATION, CONFIGURATION = 6, 7, 8
SET_ALTERNATE, GET_ALTERNATE, ALTERNATE = 9, 10, 11
CANCEL, CONTROL, BULK = 21, 100, 101
#: That the device's version, the packet sizes, long numbers and long transfers are understood.
ABILITIES: Final = 1 << 1 | 1 << 4 | 1 << 5 | 1 << 6
HIGH_SPEED: Final = 2
CANCELLED, STALLED = 1, 4

_DEVICE = struct.pack(
    "<BBHBBBBHHHBBBB", 18, 1, 0x0200, 0, 0, 0, 64, 0x0BDA, 0x2838, 0x0100, 1, 2, 3, 1
)
_CONFIGURATION = b"".join(
    (
        struct.pack("<BBHBBBBB", 9, 2, 25, 1, 1, 0, 0x80, 250),
        struct.pack("<BBBBBBBBB", 9, 4, 0, 0, 1, 0xFF, 0xFF, 0xFF, 0),
        struct.pack("<BBBBHB", 7, 5, 0x81, 2, 512, 0),
    )
)


class SimulatedStick(threading.Thread):
    """Connects to the socket at which QEMU waits for the device."""

    def __init__(self, path: Path, serial: str) -> None:
        super().__init__(daemon=True)
        self._names = ("", "Realtek", "RTL2838UHIDIR", serial)
        self._line = socket.socket(socket.AF_UNIX)
        self._line.connect(str(path))
        self._saying = threading.Lock()
        self._demodulator = [bytearray(256) for _ in range(16)]
        self._system: dict[tuple[int, int], int] = {}
        self._tuner = bytearray(256)
        #: Transfers that wait for samples, oldest first.
        self._waiting: list[tuple[int, bytes, int]] = []
        self._change = threading.Condition()
        self.sent = 0
        threading.Thread(target=self._stream, daemon=True).start()

    # What the registers say

    @property
    def centre_hz(self) -> float:
        r, d = self._tuner, self._demodulator[1]
        whole = 4 * (r[0x14] & 0x3F) + (r[0x14] >> 6) + 13
        oscillator = (
            2 * CRYSTAL * (whole + (r[0x15] | r[0x16] << 8) / 65536) / (2 << (r[0x10] >> 5))
        )
        between = (d[0x19] & 0x3F) << 16 | d[0x1A] << 8 | d[0x1B]
        if between & 0x200000:
            between -= 0x400000
        return oscillator + between * CRYSTAL / (1 << 22)

    @property
    def rate_sps(self) -> float:
        ratio = int.from_bytes(self._demodulator[1][0x9F:0xA3], "big")
        ratio |= (ratio & 0x08000000) << 1
        return CRYSTAL * (1 << 22) / ratio if ratio else 0

    # The protocol

    def _say(self, kind: int, number: int, body: bytes) -> None:
        # The first message goes out before both sides know that numbers are long.
        head = struct.pack("<III" if kind == HELLO else "<IIQ", kind, len(body), number)
        with self._saying:
            self._line.sendall(head + body)

    def _take(self, size: int) -> bytes:
        parts = b""
        while len(parts) < size:
            part = self._line.recv(size - len(parts))
            if not part:
                raise ConnectionError
            parts += part
        return parts

    def run(self) -> None:
        try:
            self._say(HELLO, 0, b"stick for a test".ljust(64, b"\0") + struct.pack("<I", ABILITIES))
            kind, size, _ = struct.unpack("<III", self._take(12))
            assert kind == HELLO
            theirs = struct.unpack_from("<I", self._take(size), 64)[0]
            assert theirs & ABILITIES == ABILITIES, "an older QEMU"
            self._plug_in()
            while True:
                kind, size, number = struct.unpack("<IIQ", self._take(16))
                self._answer(kind, number, self._take(size))
        except OSError:
            pass  # pulled out
        with self._change:
            self._waiting.clear()

    def _plug_in(self) -> None:
        def each(first: int) -> bytes:
            return bytes([first]).ljust(32, b"\0")

        vendors_own = each(0xFF) * 3
        self._say(INTERFACES, 0, struct.pack("<I", 1) + each(0) + vendors_own)
        # By number: 0 and 16 are the two ways of the control endpoint, 17 is 0x81.
        kinds, sizes = [255] * 32, [0] * 32
        kinds[0] = kinds[16] = 0
        kinds[17], sizes[0], sizes[16], sizes[17] = 2, 64, 64, 512
        self._say(ENDPOINTS, 0, bytes(kinds) + bytes(64) + struct.pack("<32H", *sizes))
        self._say(CONNECT, 0, struct.pack("<BBBBHHH", HIGH_SPEED, 0, 0, 0, 0x0BDA, 0x2838, 0x0100))

    def _answer(self, kind: int, number: int, body: bytes) -> None:
        if kind in (SET_CONFIGURATION, GET_CONFIGURATION):
            self._say(CONFIGURATION, number, bytes((0, 1)))
        elif kind in (SET_ALTERNATE, GET_ALTERNATE):
            self._say(ALTERNATE, number, bytes((0, 0, 0)))
        elif kind == CONTROL:
            endpoint, request, way, _, value, index, length = struct.unpack_from("<BBBBHHH", body)
            answer = self._control(way, request, value, index, length, body[10:])
            status = STALLED if answer is None else 0
            answer = answer or b""
            size = len(answer) if way & 0x80 else length
            head = struct.pack("<BBBBHHH", endpoint, request, way, status, value, index, size)
            self._say(CONTROL, number, head + (answer if way & 0x80 else b""))
        elif kind == BULK:
            endpoint, _, low, stream, high = struct.unpack_from("<BBHIH", body)
            assert endpoint == 0x81
            with self._change:
                self._waiting.append((number, struct.pack("<I", stream), low | high << 16))
                self._change.notify()
        elif kind == CANCEL:
            with self._change:
                found = [one for one in self._waiting if one[0] == number]
                self._waiting = [one for one in self._waiting if one[0] != number]
            for one in found:
                self._give(one, b"", CANCELLED)

    def _control(
        self, way: int, request: int, value: int, index: int, length: int, data: bytes
    ) -> bytes | None:
        if way & 0x60 == 0x40:
            return self._registers(not way & 0x80, value, index, data, length)
        if (way, request) == (0x80, 6):
            return self._describe(value >> 8, value & 0xFF, length)
        # Status, and the like: nothing out of the ordinary.
        return bytes(length) if way & 0x80 else b""

    def _describe(self, kind: int, at: int, length: int) -> bytes | None:
        if kind in (1, 2):
            return (_DEVICE if kind == 1 else _CONFIGURATION)[:length]
        if kind == 3 and at < len(self._names):
            text = self._names[at].encode("utf-16-le") if at else b"\x09\x04"
            return (bytes((len(text) + 2, 3)) + text)[:length]
        return None

    def _registers(
        self, write: bool, value: int, index: int, data: bytes, length: int
    ) -> bytes | None:
        block = (index & ~0x10) >> 8
        if block == 0 and value & 0xFF == 0x20:  # the demodulator, by pages
            page, first = self._demodulator[index & 0x0F], value >> 8
            for at, byte in enumerate(data if write else b""):
                page[(first + at) % 256] = byte
            return b"" if write else bytes(page[(first + at) % 256] for at in range(length))
        if block == 6:  # the bus to the tuner
            if value != TUNER:
                return None
            for at, byte in enumerate(data[1:] if write else b""):
                self._tuner[(data[0] + at) % 256] = byte
            # Who it is, that it holds the frequency, and that its filter is fine. The bits
            # come in the wrong order.
            return b"" if write else bytes((0x69, 0, 0x02, 0, 0x14)).ljust(length, b"\0")[:length]
        for at, byte in enumerate(data if write else b""):
            self._system[block, value + at] = byte
        return (
            b""
            if write
            else bytes(self._system.get((block, value + at), 0) for at in range(length))
        )

    # Samples

    def _give(self, waiting: tuple[int, bytes, int], data: bytes, status: int = 0) -> None:
        number, stream, _ = waiting
        head = struct.pack("<BBH", 0x81, status, len(data) & 0xFFFF)
        self._say(BULK, number, head + stream + struct.pack("<H", len(data) >> 16) + data)

    def _stream(self) -> None:
        turns = [2 * math.pi * BESIDE * at for at in range(round(1 / BESIDE))]
        period = b"".join(
            bytes((round(127.5 + 40 * math.cos(turn)), round(127.5 + 40 * math.sin(turn))))
            for turn in turns
        )
        due = time.monotonic()
        while self._line.fileno() >= 0:
            with self._change:
                if not self._change.wait_for(lambda: self._waiting, timeout=1):
                    continue
                waiting = self._waiting.pop(0)
            size, first = waiting[2], self.sent % len(period)
            # Like the stick: what nobody fetches in time is lost, and never comes faster.
            due = max(due, time.monotonic() - 0.1) + size / (2 * (self.rate_sps or 1e6))
            time.sleep(max(0.0, due - time.monotonic()))
            data = (period * (size // len(period) + 2))[first : first + size]
            self.sent += size
            try:
                self._give(waiting, data)
            except OSError:
                return
