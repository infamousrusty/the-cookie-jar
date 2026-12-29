"""A radio that does not exist, with signals that are known exactly.

It is there so that everything behind a driver can be tested without a radio, and
compared with the truth. Whatever comes from it is marked ``simulated``, in every
record and on every page.

Each file ``NAME.json`` in the folder ``SDR_SIMULATED`` is one radio. A file that
appears is a radio that is plugged in; one that disappears is one that is pulled
out, also while it works::

    {"serial": "A1", "noise_dbfs": -60, "crystal_ppm": 12.5,
     "signals": [{"hz": 100300000, "dbfs": -20},
                 {"hz": 100400000, "dbfs": -30, "on_s": 2, "every_s": 10},
                 {"hz": 100500000, "dbfs": -20, "mode": "nfm", "tone_hz": 1000}]}

The levels are those at the gain 0 dB. A signal with ``on_s`` is there for so long at the
beginning of every ``every_s`` seconds, by the clock of the machine. One with ``mode`` has a
tone in it, at 60 percent of what the mode allows. The crystal of the
radio is off by ``crystal_ppm``, so it hears another frequency than it was told unless the
correction has the same value.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Final, Literal

import numpy as np
import numpy.typing as npt
from msgspec import Meta

from ..contracts import (
    ContractError,
    CorrectionRange,
    Delivery,
    DeliveryMode,
    DeviceCapabilities,
    FoundRadio,
    FrequencyRange,
    GainRange,
    GainUnit,
    LockReport,
    Operation,
    RateRange,
    ReceiveMode,
    RetuneBoundary,
    SampleFormat,
    Transport,
    decode,
    now,
)
from ..contracts.base import PLAIN, Part
from .base import Block, Driver, OpenRadio, RadioError

log = logging.getLogger(__name__)

NAME: Final = "simulated"
_BLOCK_S: Final = 0.02
#: As long as real drivers keep samples for a slow reader.
_ROOM_S: Final = 0.2
_GAINS: Final = (0.0, 10.0, 20.0, 30.0, 40.0)
_AUTOMATIC_DB: Final = 20.0
_NOISE_SAMPLES: Final = 1 << 18
_DEPTH: Final = 0.6
#: How far speech and broadcasting move a carrier at most.
_DEVIATION_HZ: Final = {ReceiveMode.NFM: 2_500.0, ReceiveMode.WFM: 75_000.0}

_Level = Annotated[float, Meta(ge=-150, le=10)]
_Numbers = npt.NDArray[np.float64]
_Waves = npt.NDArray[np.complex128]


class Signal(Part, frozen=True, kw_only=True):
    """A carrier that is always there, or that comes and goes."""

    hz: Annotated[int, Meta(ge=0, le=10**11)]
    dbfs: _Level
    on_s: Annotated[float, Meta(gt=0, le=86_400)] | None = None
    every_s: Annotated[float, Meta(gt=0, le=86_400)] = 10.0
    mode: ReceiveMode | None = None
    tone_hz: Annotated[float, Meta(gt=0, le=20_000)] = 1_000.0

    def wave(self, offset_hz: float, seconds: _Numbers) -> _Waves:
        """The signal at full scale, so far beside the middle of what is heard."""
        tone = 2 * np.pi * self.tone_hz * seconds
        angle: Any = 2 * np.pi * offset_hz * seconds
        strength: Any = 1.0
        if self.mode is ReceiveMode.AM:
            strength = 1 + _DEPTH * np.sin(tone)
        elif self.mode in _DEVIATION_HZ:
            angle = angle - _DEPTH * _DEVIATION_HZ[self.mode] / self.tone_hz * np.cos(tone)
        elif self.mode is ReceiveMode.USB:
            angle = angle + tone
        elif self.mode is ReceiveMode.LSB:
            angle = angle - tone
        waves: _Waves = strength * np.exp(1j * angle)
        return waves


class Description(Part, frozen=True, kw_only=True):
    """What a file says about its radio."""

    serial: Annotated[str, Meta(max_length=80, pattern=PLAIN)] = ""
    signals: Annotated[tuple[Signal, ...], Meta(max_length=64)] = ()
    noise_dbfs: _Level = -60.0
    crystal_ppm: Annotated[float, Meta(ge=-1000, le=1000)] = 0.0
    #: What goes wrong: ``busy`` and ``slow`` when it is opened, ``lossy`` (one block
    #: in ten is lost, without a word), ``silent``, ``hang`` and ``crash`` while it
    #: works, and ``stubborn`` when it is told another frequency.
    fault: Literal["busy", "slow", "lossy", "silent", "hang", "crash", "stubborn"] | None = None


def create(environment: Mapping[str, str]) -> Driver:
    """The driver for the folder in ``SDR_SIMULATED``."""
    folder = environment.get("SDR_SIMULATED", "")
    if not folder:
        raise ValueError("SDR_SIMULATED does not name a folder")
    return SimulatedDriver(Path(folder))


class SimulatedDriver(Driver):
    """Radios that are files."""

    name = NAME

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def find(self) -> list[FoundRadio]:
        found = []
        for path in sorted(self._folder.glob("*.json")):
            try:
                serial = decode(Description, path.read_bytes()).serial
            except FileNotFoundError:
                continue
            except (OSError, ContractError) as exc:
                log.warning("%s describes no radio: %s", path.name, exc)
                continue
            found.append(
                FoundRadio(
                    transport=Transport.NONE,
                    product=NAME,
                    serial=serial,
                    place=path.stem,
                    drivers=(NAME,),
                    model="Simulated radio",
                    simulated=True,
                )
            )
        return found

    def open(self, radio: FoundRadio, device_id: str) -> OpenRadio:
        path = self._folder / f"{Path(radio.place).name}.json"
        try:
            description = decode(Description, path.read_bytes())
        except (OSError, ContractError):
            raise RadioError("radio_lost") from None
        if description.fault == "busy":
            raise RadioError("radio_busy")
        if description.fault == "slow":
            time.sleep(60)
        return SimulatedRadio(path, description, device_id)


class SimulatedRadio(OpenRadio):
    """Gives unsigned 8-bit samples at the speed of the clock."""

    silence_s = 1.5

    def __init__(self, path: Path, description: Description, device_id: str) -> None:
        self.capabilities = DeviceCapabilities(
            device_id=device_id,
            reported_at=now(),
            transport=Transport.NONE,
            operations=(
                Operation.CAPTURE,
                Operation.SET_FREQUENCY,
                Operation.SET_SAMPLE_RATE,
                Operation.SET_GAIN,
                Operation.SET_CORRECTION,
            ),
            modes=(
                DeliveryMode(
                    delivery=Delivery.STREAM,
                    sample_rate=(RateRange(low_sps=200_000, high_sps=2_400_000),),
                    widest_span_hz=2_400_000,
                    sample_format=SampleFormat.CU8,
                    continuous_capture=True,
                    complete=True,
                ),
            ),
            frequency=(FrequencyRange(low_hz=24_000_000, high_hz=1_766_000_000),),
            gain=GainRange(unit=GainUnit.DB, values=_GAINS, automatic=True),
            correction=CorrectionRange(low_ppm=-200, high_ppm=200, step_ppm=1.0),
            lock_report=LockReport.REPORTED,
            retune_boundary=RetuneBoundary.EXACT,
            simulated=True,
            limitations=("This radio does not exist. All its signals are made up.",),
        )
        self._path = path
        self._description = description
        self._rate, self._centre, self._gain_db, self._ppm = 0, 0, _AUTOMATIC_DB, 0.0
        # The noise repeats, but nobody can see that in a spectrum.
        random = np.random.default_rng(1)
        self._noise = random.normal(0, np.sqrt(0.5), (_NOISE_SAMPLES, 2)) @ np.array([1, 1j])
        self._next = 0
        self._started = 0.0
        self._started_us = 0
        self._blocks = 0

    # --- settings ---

    def set_sample_rate(self, samples_per_s: int) -> None:
        self._rate = samples_per_s

    def set_frequency(self, hertz: int) -> None:
        if self._description.fault == "stubborn" and self._centre:
            raise RadioError("radio_failed", "the frequency was not accepted")
        self._centre = hertz

    def set_gain(self, value: float | None) -> None:
        self._gain_db = _AUTOMATIC_DB if value is None else value

    def set_correction(self, ppm: float) -> None:
        self._ppm = ppm

    # --- samples ---

    def start(self) -> None:
        self._begin()

    def discard(self) -> None:
        self._begin()

    def _begin(self) -> None:
        self._next = 0
        self._started, self._started_us = time.monotonic(), time.time_ns() // 1000

    def read(self, patience_s: float) -> Block | None:
        fault = self._description.fault
        if fault == "silent" or not self._path.exists():
            time.sleep(patience_s)
            return None
        self._blocks += 1
        if self._blocks > 10:
            if fault == "crash":
                os.abort()
            if fault == "hang":
                time.sleep(3600)
        count = int(self._rate * _BLOCK_S)
        due = self._started + (self._next + count) / self._rate
        moment = time.monotonic()
        if due > moment + patience_s:
            time.sleep(patience_s)
            return None
        if due > moment:
            time.sleep(due - moment)
        waiting = int((moment - due) * self._rate)
        dropped = max(0, waiting - int(_ROOM_S * self._rate))
        self._next += dropped
        if fault == "lossy" and self._blocks % 10 == 0:
            self._next += count
        first, self._next = self._next, self._next + count
        data, overload = self._samples(first, count)
        return Block(
            data=data,
            samples=count,
            start_us=self._started_us + first * 1_000_000 // self._rate,
            dropped=dropped,
            overload=overload,
        )

    def _samples(self, first: int, count: int) -> tuple[bytes, bool]:
        """What the radio hears from this sample on."""
        gain = 10 ** (self._gain_db / 20)
        # It receives round this frequency, whatever it was told.
        heard = self._centre * (1 + (self._description.crystal_ppm - self._ppm) * 1e-6)
        noise = 10 ** (self._description.noise_dbfs / 20) * gain
        place = np.arange(first, first + count) % _NOISE_SAMPLES
        total = self._noise[place] * noise
        turns = np.arange(first, first + count) / self._rate
        for signal in self._description.signals:
            offset = signal.hz - heard
            if abs(offset) < self._rate / 2:
                level: Any = 10 ** (signal.dbfs / 20) * gain
                if signal.on_s is not None:
                    since = (self._started_us / 1e6) % signal.every_s
                    level = level * ((since + turns) % signal.every_s < signal.on_s)
                total = total + level * signal.wave(offset, turns)
        parts = np.empty(2 * count)
        parts[0::2], parts[1::2] = total.real, total.imag
        numbers = np.rint(parts * 127.5 + 127.5)
        overload = bool(numbers.min() < 0 or numbers.max() > 255)
        return np.clip(numbers, 0, 255).astype(np.uint8).tobytes(), overload

    def locked(self) -> bool | None:
        return True

    def stop(self) -> None:
        self._next = 0

    def close(self) -> None:
        """There is nothing to give back."""
