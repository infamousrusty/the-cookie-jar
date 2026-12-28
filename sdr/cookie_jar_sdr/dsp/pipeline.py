"""The signal processing of one open radio, on a thread of its own.

It fetches the samples, makes a line of the waterfall for each watcher, the sound for each
listener and the samples for each decoder, and measures the level. It never waits for any of
them: what it has made it hands over and forgets.
"""

from __future__ import annotations

import contextlib
import logging
import math
import socket
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Final, NamedTuple

import numpy as np

from ..contracts import ContractError, Delivery
from ..contracts.frames import Flag, SpectrumFrame, Stamp
from ..contracts.streaming import AudioChannel, Peak, Peaks, SpectrumView, Window
from ..link.decoders import DecoderChannel
from ..link.samples import Drawn, Heard, SamplesReader, Tuned
from .channel import Band
from .convert import Converter, Samples, converter
from .detect import decibels, level_dbfs, noise_floor, signals
from .ear import Ear
from .moments import Moments
from .spectrum import Cut, Line, Power, Spectrometer
from .tap import Tap
from .windows import shape

log = logging.getLogger(__name__)

#: Whoever turns a knob all the time gets no more than this share of the time, or the sound of
#: all others would suffer. So much of it can be saved up.
_FOR_CHANGES: Final = 0.2
_SAVED_S: Final = 0.05
#: How often the level and the load are measured, and peaks are told.
_VITALS_S: Final = 1.0
#: Above this share of the time pieces are left out until the second one is reached. Below
#: the third one twice as many are worked out. That takes up to twice as long, and must
#: not be too busy again.
_TOO_BUSY: Final = 0.75
_WANTED: Final = 0.5
_IDLE: Final = 0.3
#: Steps between two levels in a frame, and how far down from the strongest they reach.
_STEP_DB: Final = 0.5
_REACH_DB: Final = 127.0
_NOTHING: Final = np.float32(1e-20)
_LARGEST: Final = 2**32 - 1


#: What somebody can want of a radio: to see its spectrum, to hear a channel, or to give it to
#: a decoder.
Wanted = SpectrumView | AudioChannel | DecoderChannel


class Silence(NamedTuple):
    """Why there is no sound, or that there is some again."""

    code: str | None
    detail: str


class Shown(NamedTuple):
    """Something for one watcher or listener. The frame has no numbers yet."""

    watch: int
    frame: bytes | None = None
    note: Peaks | Silence | None = None


class Vitals(NamedTuple):
    """How the signal processing is, once a second."""

    level_dbfs: float | None = None
    #: The share of one processor core that this takes.
    load: float = 0.0
    #: The share of the time in which it had something to do. That is more, where others
    #: want the processor as well.
    busy: float = 0.0


def encoded(power: Power) -> tuple[float, bytes]:
    """The level of byte 0, and a line in steps of half a decibel."""
    level = 10 * np.log10(np.maximum(power, _NOTHING))
    floor = math.ceil(float(level.max())) - _REACH_DB
    steps = np.rint((level - floor) / _STEP_DB)
    return floor, np.clip(steps, 0, 255).astype(np.uint8).tobytes()


def _noise_points(line: Line) -> float:
    """So many points of noise make the power of one carrier."""
    return shape(line.window, len(line.power)).noise_points


class _Setting:
    """Everything that holds until the radio is set differently."""

    def __init__(self, tuned: Tuned, slowed: dict[Cut, int]) -> None:
        self.tuned = tuned
        self.configuration = tuned.configuration
        self.rate = tuned.configuration.sample_rate_sps
        #: Whether the radio hears without a break. Nothing else has a sound.
        self.streams = self.configuration.delivery is Delivery.STREAM
        #: Not there if the radio works out the spectrum itself.
        self._convert: Converter | None = None
        if self.configuration.delivery is not Delivery.SPECTRUM:
            if tuned.sample_format is None:
                raise ContractError("bad_record", "samples without a format")
            self._convert = converter(tuned.sample_format, tuned.full_scale)
        # The crystal is off by the wanted correction, and the radio has made up for a
        # part of it. So it hears this much higher than it was told, and its clock runs
        # that much faster.
        true = (1 + self.configuration.correction_ppm * 1e-6) / (1 + tuned.applied_ppm * 1e-6)
        self.centre_hz = self.configuration.centre_hz * true
        self.span_hz = self.rate * true
        #: The part of the band that the filter of the radio lets through.
        self.filtered = min(1.0, (tuned.filter_hz or self.rate) / self.rate)
        self.spectrometer: Spectrometer[int] | Moments[int] = (
            Spectrometer(self.rate, slowed) if self.streams else Moments(self.rate)
        )
        #: Up to which place in the stream each watcher needs no new list of signals.
        self._listed: dict[int, int] = {}
        #: A place in the stream, and its time.
        self._anchor = (0, 0)
        self._band: Band | None = None
        #: The place in the stream at which the band begins.
        self._band_from = 0

    def hear(self, heard: Heard) -> Samples:
        if self._convert is None:
            raise ContractError("bad_frame", "samples from a radio that gives spectra")
        samples = self._convert(heard.data)
        self._arrive(heard)
        return samples

    def see(self, drawn: Drawn) -> Drawn:
        if self._convert is not None:
            raise ContractError("bad_frame", "a spectrum from a radio that gives samples")
        self._arrive(drawn)
        return drawn

    def _arrive(self, piece: Heard | Drawn) -> None:
        place = self.spectrometer.arrive(piece.lost, piece.start_us)
        self._anchor = (place, piece.start_us)

    def lines(self, heard: Samples | Drawn, piece: Heard | Drawn) -> Iterable[tuple[int, Line]]:
        """The lines that are complete with this."""
        if isinstance(self.spectrometer, Moments):
            return self.spectrometer.feed(heard, piece.lost, overload=piece.overload)
        if isinstance(heard, Drawn):  # see() refuses it
            return ()
        return self.spectrometer.feed(heard, piece.lost, overload=piece.overload)

    def time_us(self, place: int) -> int:
        anchor, at_us = self._anchor
        return max(0, at_us + round((place - anchor) * 1_000_000 / self.rate))

    @property
    def band(self) -> Band:
        """All that is heard, for whoever listens to a part of it."""
        if self._band is None:
            self._band, self._band_from = Band(self.rate), self.spectrometer.place
        return self._band

    def leave_band(self) -> None:
        """Nobody listens now. Whoever does later begins with what is heard then."""
        self._band = None

    def place_of(self, frequency_hz: int) -> float:
        """How far from the middle of the band this is, by the clock of the radio."""
        return (frequency_hz - self.centre_hz) * self.rate / self.span_hz

    def _stamp(
        self,
        start: int,
        length: int,
        *,
        frequency_hz: int,
        lost: int,
        flags: Flag,
        analysed: float = 1.0,
    ) -> Stamp:
        flags |= Flag.UNCALIBRATED
        if self.tuned.simulated:
            flags |= Flag.SIMULATED
        return Stamp(
            subscription=0,
            sequence=0,
            time_us=self.time_us(start),
            frequency_hz=frequency_hz,
            run=self.configuration.run,
            revision=self.configuration.revision,
            interval_us=min(length * 1_000_000 // self.rate, _LARGEST),
            lost_samples=min(lost, _LARGEST),
            flags=flags,
            analysed=analysed,
        )

    def stamp(self, place: int, length: int, *, frequency_hz: int, lost: int, flags: Flag) -> Stamp:
        """For sound that begins at this sample of the band."""
        return self._stamp(
            self._band_from + place, length, frequency_hz=frequency_hz, lost=lost, flags=flags
        )

    def frame(self, line: Line, noise: float) -> bytes:
        """A line as it goes to the watcher, but for the two numbers."""
        flags = Flag.GAP if line.lost else Flag.NONE
        if line.overload:
            flags |= Flag.OVERLOAD
        floor, levels = encoded(line.power)
        return SpectrumFrame(
            stamp=self._stamp(
                line.start,
                line.length,
                frequency_hz=round(self.centre_hz),
                lost=line.lost,
                flags=flags,
                analysed=max(0.0, line.used / line.length),
            ),
            span_hz=round(self.span_hz),
            floor_dbfs=floor,
            step_db=_STEP_DB,
            noise_dbfs=level_dbfs(noise),
            point_width_hz=_noise_points(line) * self.span_hz / len(line.power),
            levels=levels,
        ).encode()

    def begin_list(self, number: int) -> None:
        """This watcher has another view, or none."""
        self._listed.pop(number, None)

    def is_list_due(self, number: int, line: Line) -> bool:
        """Whether the signals in this line shall be told. That is once a second on
        average, also where a line is as long as that and seldom ends in time."""
        end = line.start + line.length
        due = self._listed.get(number, end)
        if end + line.length // 2 < due:
            return False
        self._listed[number] = max(due, end - self.rate // 2) + self.rate
        return True

    def peaks(self, line: Line, view: SpectrumView, noise: float) -> Peaks:
        found = signals(
            line.power,
            noise,
            line.looks,
            window=line.window,
            noise_points=_noise_points(line),
            most=view.peaks,
        )
        # A burst can be too short for the size that somebody wants.
        point_hz = self.span_hz / len(line.power)
        middle = len(line.power) / 2
        return Peaks(
            noise_dbfs=level_dbfs(noise),
            peaks=tuple(
                Peak(
                    frequency_hz=max(0, round(self.centre_hz + (one.middle - middle) * point_hz)),
                    level_dbfs=level_dbfs(one.power),
                    above_noise_db=decibels(one.above_noise),
                    width_hz=max(1, round(one.width * point_hz)),
                    at_centre=abs(one.middle - middle) < 1 and one.width <= _A_CARRIER,
                )
                for one in found
            ),
        )


#: A carrier is no wider than this in any window, in points.
_A_CARRIER: Final = 8


class Pipeline:
    """Works from :meth:`start` until the radio is closed or :meth:`stop` is called."""

    def __init__(
        self,
        path: Path,
        device_id: str,
        run: int,
        show: Callable[[Pipeline, list[Shown]], None],
    ) -> None:
        self._path = path
        self.device_id = device_id
        self.run = run
        self._show = show
        #: What is wanted now under each number, if that is new. The oldest is first.
        self._changes: dict[int, Wanted | None] = {}
        self._changing = threading.Lock()
        #: So many seconds may be spent on changes.
        self._spare_s = _SAVED_S
        self._views: dict[int, SpectrumView] = {}
        self._ears: dict[int, Ear | Tap] = {}
        #: What each listener was told last about why there is no sound.
        self._told: dict[int, Silence] = {}
        self._end = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._thread = threading.Thread(target=self._work, name=f"radio {run}", daemon=True)
        self.vitals = Vitals()

    # --- from the event loop ---

    def start(self) -> None:
        self._thread.start()

    @property
    def works(self) -> bool:
        return self._thread.is_alive()

    def watch(self, number: int, wanted: Wanted | None) -> None:
        """Give lines or sound to this one from now on, or nothing more. Only the newest wish
        counts, if several come before the thread gets to them."""
        with self._changing:
            self._changes[number] = wanted

    def stop(self) -> None:
        """End soon. Nothing of it is waited for. If the thread has not connected yet, it
        finds the end as soon as it has."""
        with contextlib.suppress(OSError):  # the thread has ended by itself
            self._end.shutdown(socket.SHUT_RDWR)

    def join(self, patience_s: float) -> None:
        self._thread.join(patience_s)

    # --- on the thread ---

    def _work(self) -> None:
        try:
            with self._end:
                self._end.connect(str(self._path))
                self._listen(SamplesReader(self._end))
        except OSError as exc:
            log.info("the samples of %s have ended: %s", self.device_id, type(exc).__name__)
        except ContractError as exc:
            log.warning("the samples of %s cannot be understood: %s", self.device_id, exc)
        except Exception:
            log.exception("the signal processing of %s has failed", self.device_id)

    def _listen(self, reader: SamplesReader) -> None:
        setting: _Setting | None = None
        gauge = _Gauge()
        while (piece := gauge.idle(reader.read)) is not None:
            if isinstance(piece, Tuned):
                have = piece.configuration
                if (have.device_id, have.run) != (self.device_id, self.run):
                    raise ContractError("bad_record", "the samples of another radio")
                setting = _Setting(piece, {} if setting is None else setting.spectrometer.slowed)
                for number, view in self._views.items():
                    setting.spectrometer.watch(number, view)
                for ear in self._ears.values():
                    ear.enter(setting)
                gauge.begin_level()
                continue
            if setting is None:
                raise ContractError("bad_frame", "samples without a setting")
            if isinstance(piece, Heard):
                samples = setting.hear(piece)
                self._take_changes(setting, _passed_s(setting, len(samples)))
                gauge.add(samples)
                self._hand_over(setting, samples, piece)
            else:
                drawn = setting.see(piece)
                self._take_changes(setting, _passed_s(setting, drawn.spanned))
                gauge.see(drawn)
                self._hand_over(setting, drawn, piece)
            if (vitals := gauge.look()) is not None:
                self.vitals = vitals
                self._keep_up(setting, vitals.busy)

    def _take_changes(self, setting: _Setting, passed_s: float) -> None:
        """Do what is wanted now, as far as there is time for it. The rest waits for the next
        samples. ``passed_s`` is how long these ones took."""
        self._spare_s = min(_SAVED_S, self._spare_s + _FOR_CHANGES * passed_s)
        while self._spare_s > 0:
            with self._changing:
                if not self._changes:
                    return
                number = next(iter(self._changes))
                wanted = self._changes.pop(number)
            begun = time.thread_time()
            self._change(setting, number, wanted)
            self._spare_s -= time.thread_time() - begun

    def _change(self, setting: _Setting, number: int, wanted: Wanted | None) -> None:
        ear = self._ears.get(number)
        if isinstance(wanted, AudioChannel) and isinstance(ear, Ear):
            ear.change(wanted)
            return
        # What this number stood for is over, also if something else comes in its place.
        self._ears.pop(number, None)
        self._told.pop(number, None)
        setting.begin_list(number)
        if self._views.pop(number, None) is not None:
            setting.spectrometer.unwatch(number)
        if isinstance(wanted, AudioChannel | DecoderChannel):
            fresh = Ear(wanted) if isinstance(wanted, AudioChannel) else Tap(wanted)
            fresh.enter(setting)
            self._ears[number] = fresh
        elif wanted is not None:
            self._views[number] = wanted
            setting.spectrometer.watch(number, wanted)

    def _hand_over(self, setting: _Setting, heard: Samples | Drawn, piece: Heard | Drawn) -> None:
        # The sound goes first: a line of the picture can wait, and an ear hears it.
        shown = list(self._sounds(setting, heard, piece))
        for key, line in setting.lines(heard, piece):
            view = self._views[key]
            noise = noise_floor(line.power, line.looks, setting.filtered)
            peaks = None
            if view.peaks and setting.is_list_due(key, line):
                peaks = setting.peaks(line, view, noise)
            shown.append(Shown(key, setting.frame(line, noise), peaks))
        if shown:
            self._show(self, shown)

    def _sounds(
        self, setting: _Setting, heard: Samples | Drawn, piece: Heard | Drawn
    ) -> Iterable[Shown]:
        for number, ear in self._ears.items():
            why = Silence(None, "")
            if ear.problem is not None:
                why = Silence(ear.problem.code, ear.problem.detail)
            if self._told.get(number) != why:
                self._told[number] = why
                yield Shown(number, note=why)
            ear.note(piece.lost, overload=piece.overload)
        can_hear = any(ear.problem is None for ear in self._ears.values())
        if can_hear and not isinstance(heard, Drawn):
            for part in setting.band.feed(heard, piece.lost):
                for number, ear in self._ears.items():
                    frame = ear.feed(part)
                    if frame is not None:
                        yield Shown(number, frame)
        else:
            setting.leave_band()

    def _keep_up(self, setting: _Setting, busy: float) -> None:
        """Leave pieces out before samples are lost, because a frame says what was left
        out, and what comes later than the spectrum needs every sample."""
        spectrometer = setting.spectrometer
        before = dict(spectrometer.slowed)
        if busy > _TOO_BUSY:
            spectrometer.ease(_WANTED / busy)
        elif busy < _IDLE:
            spectrometer.recover()
        spectrometer.begin_count()
        if spectrometer.slowed != before:
            slowed = ", ".join(
                f"one of {one_of} for {size} points with {window}"
                for (size, window, _), one_of in spectrometer.slowed.items()
            )
            log.info("%s: pieces worked out: %s", self.device_id, slowed or "all")


def _passed_s(setting: _Setting, samples: int) -> float:
    """How long this took. What comes now and then leaves time for changes in between."""
    return samples / setting.rate if setting.streams else _VITALS_S


class _Gauge:
    """The level of everything that is heard, and the load of this thread."""

    def __init__(self) -> None:
        self.begin_level()
        self._begin()

    def begin_level(self) -> None:
        """What was heard so far was heard elsewhere, or is told."""
        self._power, self._samples = 0.0, 0

    def _begin(self) -> None:
        self._since, self._worked = time.monotonic(), time.thread_time()
        self._idle = 0.0

    def idle[T](self, wait: Callable[[], T]) -> T:
        """Wait for something. That is no work."""
        begun = time.monotonic()
        try:
            return wait()
        finally:
            self._idle += time.monotonic() - begun

    def add(self, samples: Samples) -> None:
        self._power += float(np.vdot(samples, samples).real)
        self._samples += len(samples)

    def see(self, drawn: Drawn) -> None:
        """The same from a spectrum: all its points together, of which the window has made
        half as many again."""
        levels = np.frombuffer(drawn.levels, np.uint8) * (drawn.step_db / 10)
        power = 10 ** (drawn.floor_dbfs / 10) * float(np.power(10.0, levels).sum())
        self._power += power / shape(Window.HANN, len(levels)).noise_points * drawn.spanned
        self._samples += drawn.spanned

    def look(self) -> Vitals | None:
        passed = time.monotonic() - self._since
        if passed < _VITALS_S:
            return None
        vitals = Vitals(
            level_dbfs=level_dbfs(self._power / self._samples) if self._samples else None,
            load=min(1.0, (time.thread_time() - self._worked) / passed),
            busy=max(0.0, 1 - self._idle / passed),
        )
        self.begin_level()
        self._begin()
        return vitals
