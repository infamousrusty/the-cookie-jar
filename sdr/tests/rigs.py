"""One radio for each way in which a radio can be reached.

Behind all of them is the same signal, so the same tests can ask all of them the same
questions. Only the USB stick does not exist: the libraries and the servers above it
are the real ones.
"""

from __future__ import annotations

import contextlib
import json
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from sticks import Sockets, native

from cookie_jar_sdr.contracts import FoundRadio, IdKind, ReceiverConfiguration, new_id
from cookie_jar_sdr.contracts.capabilities import SampleFormat
from cookie_jar_sdr.drivers import OpenRadio, load
from cookie_jar_sdr.drivers.base import Block, Driver

DEVICE = new_id(IdKind.DEVICE)
#: The signal, and its level with 0 dB of gain.
SIGNAL_HZ = 100_300_000
SIGNAL_DBFS = -40.0
SOCKET = "1-1.4"
SERIAL = "44405198"
WAYS = ("simulated", "rtlsdr", "soapy", "soapy-remote", "rtltcp")
#: The middle and the scale of each format of samples.
_SCALES = {
    SampleFormat.CU8: (np.uint8, 127.5, 127.5),
    SampleFormat.CS8: (np.int8, 0.0, 128.0),
    SampleFormat.CS16: (np.int16, 0.0, 32768.0),
    SampleFormat.CF32: (np.float32, 0.0, 1.0),
}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _listens(port: int) -> bool:
    """Whether somebody waits for calls there. Calling would use up the one place that
    ``rtl_tcp`` has."""
    tables = [Path(f"/proc/net/{name}") for name in ("tcp", "tcp6")]
    lines = "".join(table.read_text() for table in tables if table.exists())
    return any(
        fields[1].endswith(f":{port:04X}") and fields[3] == "0A"
        for fields in (line.split() for line in lines.splitlines())
    )


class Rig:
    """A driver, and the one radio that it finds."""

    def __init__(self, way: str, folder: Path) -> None:
        self.way = way
        self.folder = folder
        self.server: subprocess.Popen[bytes] | None = None
        self.sockets: Sockets | None = None
        self.port = 0
        name = {"soapy-remote": "soapy"}.get(way, way)
        if way == "simulated":
            self.environment = {"SDR_SIMULATED": str(folder)}
            self.describe(crystal_ppm=0.0)
        else:
            self.sockets = Sockets(folder)
            self.sockets.plug(SOCKET, serial=SERIAL, signals=f"{SIGNAL_HZ} {SIGNAL_DBFS}")
            self.environment = self.sockets.environment
        if way in ("soapy-remote", "rtltcp"):
            self.serve()
        self.driver: Driver = load(name, self.environment)

    def describe(self, *, crystal_ppm: float) -> None:
        """How far the crystal of the radio is off, from the next opening on."""
        if self.sockets is None:
            signal = {"hz": SIGNAL_HZ, "dbfs": SIGNAL_DBFS}
            text = json.dumps({"signals": [signal], "crystal_ppm": crystal_ppm})
            (self.folder / "one.json").write_text(text, "utf-8")
        else:
            stick = self.sockets.folder / "sys" / "bus" / "usb" / "devices" / SOCKET
            (stick / "crystal_ppm").write_text(str(crystal_ppm), "utf-8")
            if self.way == "rtltcp":
                # Its server has the stick open from its start on.
                self.end()
                self.serve()

    def serve(self) -> None:
        """Start the server that the way leads through."""
        assert self.sockets
        self.port = self.port or free_port()
        programs = native() / "bin"
        if self.way == "rtltcp":
            command = [str(programs / "rtl_tcp"), "-a", "127.0.0.1", "-p", str(self.port)]
            self.environment["SDR_RTLTCP"] = f"127.0.0.1:{self.port}"
        else:
            address = f"tcp://127.0.0.1:{self.port}"
            command = [str(programs / "SoapySDRServer"), f"--bind={address}"]
            self.environment["SDR_SOAPY"] = f"driver=remote,remote={address}"
        self.server = subprocess.Popen(
            command,
            env=self.sockets.environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        end = time.monotonic() + 10
        while not _listens(self.port):
            assert self.server.poll() is None, "the server has ended"
            assert time.monotonic() < end, "the server does not begin"
            time.sleep(0.02)

    def found(self) -> FoundRadio:
        """The radio, which this way is for."""
        radios = self.driver.find()
        if self.way == "soapy-remote":
            # The stick is in this machine as well, and found there too.
            radios = [radio for radio in radios if radio.place.startswith("driver=")]
        (radio,) = radios
        return radio

    def open(self) -> OpenRadio:
        return self.driver.open(self.found(), DEVICE)

    def lose(self) -> None:
        """Pull the radio out."""
        if self.sockets is None:
            (self.folder / "one.json").unlink()
        else:
            self.sockets.pull(SOCKET)

    def end(self) -> None:
        if self.server is not None:
            self.server.kill()
            self.server.wait(10)


@contextlib.contextmanager
def rig(way: str, folder: Path) -> Iterator[Rig]:
    made = Rig(way, folder)
    try:
        yield made
    finally:
        made.end()


def settings(radio: OpenRadio, **changes: object) -> ReceiverConfiguration:
    """The middle of the band is 300 kHz below the signal."""
    fields: dict[str, object] = {
        "device_id": DEVICE,
        "run": 0,
        "revision": 0,
        "centre_hz": 100_000_000,
        "sample_rate_sps": 2_400_000,
        "gain": gain(radio, 20.0),
        "correction_ppm": 0.0,
    }
    return ReceiverConfiguration(**{**fields, **changes})  # type: ignore[arg-type]


def gain(radio: OpenRadio, about: float) -> float:
    """The value next to this one of those that the radio has."""
    assert radio.capabilities.gain
    return min(radio.capabilities.gain.values, key=lambda value: abs(value - about))


def begin(radio: OpenRadio, **changes: object) -> ReceiverConfiguration:
    """As the agent does it."""
    wanted = settings(radio, **changes)
    radio.apply(wanted, None)
    radio.start()
    radio.discard()
    return wanted


def next_block(radio: OpenRadio) -> Block:
    end = time.monotonic() + 3
    while time.monotonic() < end:
        block = radio.read(0.1)
        if block is not None:
            return block
    raise AssertionError("no samples")


def hear(radio: OpenRadio, wanted: ReceiverConfiguration) -> tuple[float, float]:
    """Where the strongest signal is, and its level in dBFS."""
    blocks, count = [], 0
    while count < 1 << 17:
        blocks.append(next_block(radio))
        count += blocks[-1].samples
    kind, middle, scale = _SCALES[radio.capabilities.modes[0].sample_format]
    numbers = np.frombuffer(b"".join(bytes(b.data) for b in blocks), kind).astype(float)
    samples = ((numbers[0::2] - middle) + 1j * (numbers[1::2] - middle)) / scale
    samples = samples[: 1 << 17]
    window = np.hanning(len(samples))
    power = np.abs(np.fft.fftshift(np.fft.fft(samples * window) / window.sum())) ** 2
    # The very middle belongs to the receiver itself.
    middle_bin = len(samples) // 2
    power[middle_bin - 3 : middle_bin + 4] = 0
    peak = int(power.argmax())
    offset = (peak - middle_bin) * wanted.sample_rate_sps / len(samples)
    # The window spreads a signal over some lines, and one and a half of them count.
    whole = power[max(0, peak - 3) : peak + 4].sum() / 1.5
    return wanted.centre_hz + offset, 10 * float(np.log10(whole))
