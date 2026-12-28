"""An ESP32 board with ESP-SDR that does not exist, at the end of a pseudo-terminal.

It says and sends what the documents of the firmware describe (protocol version 6), and hears
signals that are made up here. What a real board does with its aerial is not in it.
"""

from __future__ import annotations

import json
import os
import re
import select
import struct
import threading
import time
import tty
import zlib
from pathlib import Path

import numpy as np

from cookie_jar_sdr.hardware import esp32

CODES = (80.0, 40.0, 20.0, 10.0, 8.0, 4.0, 16.0, 32.0, 10.666667, 6.4)
RATES = [int(rate * 1_000_000) for rate in CODES]
#: What each firmware calls itself, how long a burst it takes, and its filters.
CHIPS = {
    "ESP32": ("ESP32SDR", 16_380, (12, 67)),
    "ESP32-C2": ("C2SDR", 8_190, (12, 20)),
    "ESP32-C3": ("C3SDR", 16_380, (14, 62)),
    "ESP32-C5": ("C5SDR", 16_380, (11, 48)),
    "ESP32-C6": ("C6SDR", 16_380, (12, 54)),
    "ESP32-C61": ("C61SDR", 16_380, (13, 54)),
    "ESP32-H2": ("H2SDR", 16_380, (4, 11)),
    "ESP32-S2": ("S2SDR", 12_284, (15, 60)),
    "ESP32-S3": ("S3SDR", 16_380, (13, 69)),
    "ESP32-S31": ("S31SDR", 16_380, (13, 54)),
}
SIGNAL_HZ, SIGNAL_DBFS = 2_442_300_000, -20.0


class Board:
    """The board. ``faults`` say what goes wrong; each is explained where it is used."""

    def __init__(self, chip="ESP32-S3", usb=True, *, signals=None, noise_dbfs=-45.0, **faults):
        self.chip, self.usb = esp32.CHIPS[chip], usb
        self.name, self.longest, self.filters = CHIPS[chip]
        self.signals = [(SIGNAL_HZ, SIGNAL_DBFS)] if signals is None else signals
        self.noise_dbfs = noise_dbfs
        self.faults = faults
        self.orders: list[str] = []
        self._forget()
        self.bursts = self.runs = 0
        self._random = np.random.default_rng(1)
        self._master, self._slave = os.openpty()
        tty.setraw(self._slave)
        self.port = os.ttyname(self._slave)
        os.set_blocking(self._master, False)
        self._said = bytearray()
        self._over = threading.Event()
        self._begun = time.monotonic()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _forget(self):
        """How it is set after its start."""
        self.mhz, self.offset_khz, self.gain = 2412, 0, -1
        self.filter_mhz = self.filters[1]

    # --- the place of the port in the machine ---

    def plug(self, sysfs: Path, socket="1-1.4", *, serial="34:85:18:00:00:01"):
        """What Linux says of the port."""
        product = "0002" if self.chip.name == "ESP32-S2" else "1001"
        vendor, product = ("303a", product) if self.usb else ("10c4", "ea60")
        device = sysfs / "devices" / "usb1" / socket
        (device / f"{socket}:1.0").mkdir(parents=True, exist_ok=True)
        for name, text in {"idVendor": vendor, "idProduct": product, "serial": serial}.items():
            (device / name).write_text(text + "\n", "utf-8")
        numbers = os.stat(self.port).st_rdev
        place = sysfs / "dev" / "char" / f"{os.major(numbers)}:{os.minor(numbers)}"
        place.mkdir(parents=True, exist_ok=True)
        (place / "device").symlink_to(device / f"{socket}:1.0")

    def beside(self, machine):
        """Plug it into this machine, and tell its agent of it before that starts."""
        sysfs = machine.folder.parent / "sysfs"
        self.plug(sysfs)
        machine.environment |= {
            "SDR_DRIVERS": "espsdr",
            "SDR_SERIAL": self.port,
            "SDR_SYSFS_DIR": str(sysfs),
        }

    def pull(self):
        """Its port is gone."""
        if not self._over.is_set():
            self._over.set()
            self._thread.join(5)
            os.close(self._master)
            os.close(self._slave)

    # --- its serial side ---

    def _send(self, data: bytes) -> bool:
        """All of it, or nothing more if nobody has read for two seconds."""
        rest, end = memoryview(data), time.monotonic() + 2
        while len(rest) and not self._over.is_set():
            try:
                rest = rest[os.write(self._master, rest) :]
                end = time.monotonic() + 2
            except BlockingIOError:
                if time.monotonic() > end:
                    return False
                select.select([], [self._master], [], 0.05)
        return not len(rest)

    def _reply(self, text: str) -> None:
        self._send(text.encode() + b"\n")

    def _hear(self, patience_s: float) -> None:
        if select.select([self._master], [], [], patience_s)[0]:
            self._said += os.read(self._master, 4096)

    def _told_to_stop(self) -> bool:
        """Any line ends a capture, and only that line is gone."""
        self._hear(0)
        if not self._said:
            return False
        end = self._said.find(b"\n")
        del self._said[: len(self._said) if end < 0 else end + 1]
        return True

    def _serve(self) -> None:
        # ``boot_s``: it starts again when the port is opened, and talks about that.
        boot_s = self.faults.get("boot_s", 0)
        while not self._over.is_set() and time.monotonic() < self._begun + boot_s:
            self._send(b"I (31) boot: ESP-IDF 2nd stage bootloader\r\n\xf0\x00")
            self._said.clear()
            self._hear(0.05)
            self._said.clear()
        while not self._over.is_set():
            self._hear(0.05)
            while (end := self._said.find(b"\n")) >= 0:
                line = bytes(self._said[:end]).decode("ascii", "replace").strip("\r")
                del self._said[: end + 1]
                if line:
                    self.orders.append(line)
                    self._obey(line)

    # --- what it understands ---

    def _rates(self) -> list[int]:
        return [int(rate * 1_000_000) for rate in self.chip.rates]

    def _obey(self, line: str) -> None:
        # ``deaf``: it is no such board, and answers nothing.
        if self.faults.get("deaf"):
            return
        # ``busy``: somebody uses it at its other port.
        if self.faults.get("busy"):
            return self._reply("ERR busy")
        word, _, rest = line.partition(" ")
        # ``instead``: other answers than the usual ones.
        if word in self.faults.get("instead", {}):
            return self._reply(self.faults["instead"][word])
        plain = {
            "SYNC": line,
            "INFO": f"{self.name} 6 burst {self.longest}",
            "RELEASE": "OK",
            "TRANSPORT?": "TRANSPORT USB 0" if self.usb else "TRANSPORT UART 2000000",
            "RANGE?": "RANGE 100 6000 1",
            "CAPS": "CAPS VERSION GPIO SPEC SPECN SPECCAPS SPECSTAT DCT UARTBAUD RXLIMITS"
            " SERIALLEASE TUNEEXT GAIN HWAGC IQ8",
            "VERSION?": "VERSION "
            + json.dumps(
                {
                    "revision": "b1e65189a900542ff18358095e01506b3e513afc"
                    + self.faults.get("changed", ""),
                    "build_date": "2026-10-17",
                    "build_timestamp": "2026-10-17T10:00:00Z",
                    "profile": self.chip.name.lower().replace("-", ""),
                }
            ),
        }
        if word in plain:
            return self._reply(plain[word])
        if word == "LIMITS?":
            most = self.faults.get("gain_max", self.chip.gain_max)
            limits = {
                "gain": [self.chip.gain_min, most, 1],
                "bandwidth": [*self.filters, 1, 0],
                "rates": self._rates(),
                "bits": [8, 10],
            }
            return self._reply("LIMITS " + json.dumps(limits, separators=(",", ":")))
        if word == "SPECINFO?":
            return self._reply("SPECINFO " + json.dumps(self._spectra(), separators=(",", ":")))
        order = {
            "FREQ": self._tune,
            "FOFS": self._shift,
            "GAIN": self._amplify,
            "BANDWIDTH": self._filter,
            "CAP20": self._burst,
            "SPEC": self._spectrum,
            "IQS": self._stream,
        }.get(word)
        if order is None or not order(rest):
            self._reply("ERR command")

    def _spectra(self) -> dict:
        # The S3 tells of the same ones at its other port, and refuses them there.
        by_usb = self.usb or self.chip.stream
        found = esp32.usual(
            self.chip, esp32.Transport.USB if by_usb else esp32.Transport.SERIAL
        ).spectra
        profiles = [
            [rate, RATES.index(rate), size, 1 + 3 * runs, 6 if runs else 2, int(runs)]
            for rate, size, runs in found
        ]
        runs = any(one[5] for one in profiles)
        carries = ["USB"] if runs or self.chip.stream else ["USB", "UART"]
        return {"continuous": runs, "transports": carries, "profiles": profiles}

    def _tune(self, rest: str) -> bool:
        if not re.fullmatch(r"\d+", rest) or not 100 <= int(rest) <= 6000:
            return False
        self.mhz = int(rest)
        self._reply("OK")
        return True

    def _shift(self, rest: str) -> bool:
        if (
            self.chip.name != "ESP32-S3"
            or not re.fullmatch(r"-?\d+", rest)
            or abs(int(rest)) > 1000
        ):
            return False
        self.offset_khz = int(rest)
        self._reply("OK")
        return True

    def _amplify(self, rest: str) -> bool:
        mode, _, index = rest.partition(" ")
        if mode == "HARDWARE" and not index:
            self.gain = -1
        elif mode == "MANUAL" and self.chip.gain_min <= int(index or -1) <= self._most_gain():
            self.gain = int(index)
        else:
            return False
        self._reply("OK")
        return True

    def _most_gain(self) -> int:
        """``gain_above``: from a frequency on, it has fewer steps."""
        start, most = self.faults.get("gain_above", (9999, 0))
        return most if self.mhz >= start else self.chip.gain_max

    def _filter(self, rest: str) -> bool:
        if not self.filters[0] <= int(rest) <= self.filters[1] and int(rest):
            return False
        self.filter_mhz = int(rest) or self.filters[1]
        self._reply("OK")
        return True

    # --- what it hears ---

    @property
    def hertz(self) -> float:
        """Where it is tuned to. Low down the offset counts for less."""
        offset = self.offset_khz * 1000
        return self.mhz * 1e6 + (offset / 1.2 if 1842 <= self.mhz < 2210 else offset)

    def _samples(self, middle_hz: float, rate: float, count: int, first: int = 0):
        """At full scale 1.0, and mirrored as the chip gives them."""
        parts = self._random.normal(0, np.sqrt(0.5), (count, 2)) @ np.array([1, 1j])
        total = parts * 10 ** (self.noise_dbfs / 20)
        turns = np.arange(first, first + count) / rate
        for hertz, dbfs in self.signals:
            if abs(hertz - middle_hz) < rate / 2:
                total += 10 ** (dbfs / 20) * np.exp(2j * np.pi * (hertz - middle_hz) * turns)
        if self.filter_mhz * 1e6 < rate:
            # What its filter leaves is that much weaker.
            away = np.abs(np.fft.fftfreq(count, 1 / rate))
            weaker = np.where(away > self.filter_mhz * 5e5, 10 ** (-25 / 20), 1.0)
            total = np.fft.ifft(np.fft.fft(total) * weaker)
        # As if one step of the gain were one decibel.
        return np.conj(total) * 10 ** ((0 if self.gain < 0 else self.gain - 40) / 20)

    def _burst(self, rest: str) -> bool:
        samples, code = (int(part) for part in rest.split(" "))
        if not 256 <= samples <= self.longest or RATES[code] not in self._rates():
            return False
        self.bursts += 1
        # ``fails``: so many captures come to nothing.
        if self.bursts <= self.faults.get("fails", 0):
            self._reply("ERR capture_timeout")
            return True
        heard = self._samples(self.hertz, RATES[code], samples) * 512
        i, q = (
            np.clip(np.rint(part), -512, 511).astype(np.int64) & 1023
            for part in (heard.real, heard.imag)
        )
        words = (i | q << 10).astype(np.uint64)
        if samples % 2:
            words = np.append(words, np.uint64(0))
        packed = (words[0::2] | words[1::2] << np.uint64(20)).astype("<u8")
        data = packed.view(np.uint8).reshape(-1, 8)[:, :5].tobytes()[: (20 * samples + 7) // 8]
        crc = zlib.crc32(data)
        # ``resets``: at this capture its supply fails for a moment.
        if self.bursts == self.faults.get("resets"):
            self._send(f"DATA {samples} {crc:08x} 9\n".encode() + data[:500])
            self._forget()
            self._send(b"\r\nESP-ROM:esp32c3-api1-20210207\r\nrst:0xf (BROWNOUT_RST)\r\n")
            return True
        # ``cuts``: this one begins without the end of its first line.
        if self.bursts == self.faults.get("cuts"):
            self._send(f"DATA {samples} {crc:08x} 9".encode() + data)
            return True
        # ``spoils`` and ``loses``: a bit or a byte of these captures, counted from 1.
        if self.bursts in self.faults.get("spoils", ()):
            data = data[:99] + bytes([data[99] ^ 1]) + data[100:]
        if self.bursts in self.faults.get("loses", ()):
            data = data[:99] + data[100:]
        self._send(
            f"DATA {samples} {crc:08x} {samples * 1_000_000 // RATES[code]}\n".encode() + data
        )
        return True

    def _last_word(self, word: str, stopped: bool, status: int = 0) -> None:
        self._reply(f"{word} {status} 0 1 1 1 0 0 1 0 0 1 {int(stopped)}")

    def _run(self, word: str, frame) -> None:
        """Send frames until somebody says something."""
        self.runs += 1
        number, stopped = 0, False
        # ``ends``: so many runs end by themselves after three frames.
        ends = self.runs <= self.faults.get("ends", 0)
        while not self._over.is_set() and not (ends and number == 3):
            if self._told_to_stop():
                stopped = True
                break
            data = frame(number)
            data += struct.pack("<I", zlib.crc32(data))
            if number in self.faults.get("spoils", ()):
                data = data[:40] + bytes([data[40] ^ 1]) + data[41:]
            if number in self.faults.get("loses", ()):
                data = data[:40] + data[41:]
            if not self._send(data):
                break
            number += 1
        self._last_word(word, stopped, status=0 if stopped else 2)

    def _spectrum(self, rest: str) -> bool:
        ms, stride, units, detector, code, size = (int(part) for part in rest.split(" "))
        rate = RATES[code]
        runs = [
            one[5]
            for one in self._spectra()["profiles"]
            if one[:5] == [rate, code, size, stride, units]
        ]
        if ms or detector or not runs:
            return False
        if not self.usb and self.chip.stream:
            self._reply("ERR transport")
            return True
        self._reply(f"SPEC {size} {rate} {size} {self.mhz}")
        window = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / size)
        begun = time.monotonic()
        spanned = size * stride * units

        def frame(number: int) -> bytes:
            # It hears without a break, or looks once in a while.
            every_s = max(0.02, spanned / rate)
            time.sleep(max(0.0, begun + (number + 1) * every_s - time.monotonic()))
            # ``leaves_out``: so many frames that nobody fetched in time, after the second.
            left_out = self.faults.get("leaves_out", 0) if number >= 2 else 0
            first = round(number * every_s * rate)
            power = np.zeros(size)
            for unit in range(units):
                heard = self._samples(self.hertz, rate, size, first + unit * size * stride)
                power += np.abs(np.fft.fft(heard * 32_767 * window) / size) ** 2
            codes = 20 * np.log10(np.maximum(power / units, 1))
            head = struct.pack(
                *("<4sIQIHBBHBB", b"SPC1", number + left_out, first, spanned, units),
                *(0 if runs[0] else 8, 0, left_out, size.bit_length() - 1, 2),
            )
            return head + np.clip(np.rint(codes), 0, 255).astype(np.uint8).tobytes()

        self._run("SPECEND", frame)
        return True

    def _stream(self, rest: str) -> bool:
        ms, decimation, bits, code, shift, mode = (int(part) for part in rest.split(" "))
        if self.chip.name != "ESP32-S3" or (ms, code, mode) != (0, 6, 2):
            return False
        if not self.usb:
            self._reply("ERR transport")
            return True
        rate = 16_000_000 // decimation
        self._reply(f"IQS {rate} {decimation} {bits} {shift} {mode} {self.mhz}")
        samples = 1024 * 4 // bits
        begun, skipped = time.monotonic(), 0

        def frame(number: int) -> bytes:
            nonlocal skipped
            # ``gaps``: before these frames so many others are missing.
            skipped += samples * self.faults.get("gaps", {}).get(number, 0)
            first = number * samples + skipped
            time.sleep(max(0.0, begun + (first + samples) / rate - time.monotonic()))
            heard = self._samples(self.hertz + 4_000_000, rate, samples, first) * (16_384 >> shift)
            parts = np.stack((heard.real, heard.imag), axis=1)
            limit = 2 ** (bits - 1)
            numbers = np.clip(np.rint(parts), -limit, limit - 1).astype(f"<i{bits // 8}")
            head = struct.pack(
                "<4sIQHBBHBB", b"IQS1", number, first, samples, bits, 0, decimation, 0, shift
            )
            return head + numbers.tobytes()

        self._run("IQSEND", frame)
        return True
