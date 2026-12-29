"""A band with signals that are known exactly, and a scanner's hands in it.

Time passes only when the scan waits, so an hour takes a moment. The spectra are made of
samples and by the real signal processing, or, much faster, as that would make them.
"""

from __future__ import annotations

import asyncio
import itertools
import math
from typing import NamedTuple

import msgspec
import numpy as np

import cookie_jar_sdr.contracts as c
from cookie_jar_sdr.dsp.detect import level_dbfs, noise_floor
from cookie_jar_sdr.dsp.pipeline import encoded
from cookie_jar_sdr.dsp.spectrum import Spectrometer
from cookie_jar_sdr.dsp.windows import shape
from cookie_jar_sdr.interface.scans import ScanAction
from cookie_jar_sdr.link.scans import Begin, Place, RadioIs, Wish, Work
from cookie_jar_sdr.scanner.engine import Scan

START_US = 1_800_000_000_000_000
DEVICE = c.new_id(c.IdKind.DEVICE)
RATE = 2_400_000


class Station(NamedTuple):
    """Something that sends."""

    hz: float
    dbfs: float
    #: Zero is a carrier.
    width_hz: float = 0.0
    #: From when to when, in seconds.
    on: tuple[tuple[float, float], ...] = ((0.0, math.inf),)

    def share(self, begin: float, end: float) -> float:
        """How much of this time it sends."""
        there = sum(max(0.0, min(end, b) - max(begin, a)) for a, b in self.on)
        return there / (end - begin)


def offer(**changes):
    """What a radio like an RTL-SDR stick offers."""
    fields = {
        "device_id": DEVICE,
        "reported_at": c.now(),
        "transport": c.Transport.USB,
        "operations": (
            c.Operation.CAPTURE,
            c.Operation.SET_FREQUENCY,
            c.Operation.SET_SAMPLE_RATE,
        ),
        "modes": (
            c.DeliveryMode(
                delivery=c.Delivery.STREAM,
                sample_rate=(c.RateRange(low_sps=10_000, high_sps=2_400_000),),
                widest_span_hz=2_400_000,
                sample_format=c.SampleFormat.CU8,
                continuous_capture=True,
                complete=True,
            ),
        ),
        "frequency": (c.FrequencyRange(low_hz=24_000_000, high_hz=1_766_000_000),),
        "lock_report": c.LockReport.UNKNOWN,
        "retune_boundary": c.RetuneBoundary.GUARD_TIME,
        "retune_guard_s": 0.06,
    }
    return c.DeviceCapabilities(**{**fields, **changes})


def configuration(rate=RATE):
    return c.ReceiverConfiguration(
        device_id=DEVICE, run=0, revision=0, centre_hz=0, sample_rate_sps=rate
    )


def profile(mode=c.ScanMode.ACTIVITY, **changes):
    fields = {
        "profile_id": c.new_id(c.IdKind.PROFILE),
        "name": "Test",
        "mode": mode,
        "created_at": c.now(),
        "changed_at": c.now(),
    }
    return c.ScanProfile(**{**fields, **changes})


def places(*frequencies, width_hz=12_500, mode=c.ReceiveMode.NFM):
    return tuple(
        Place(
            bookmark_id=c.new_id(c.IdKind.BOOKMARK),
            frequency_hz=hz,
            mode=mode,
            bandwidth_hz=width_hz,
        )
        for hz in frequencies
    )


def a_job(of, **changes):
    moment = c.now()
    fields = {
        "job_id": c.new_id(c.IdKind.JOB),
        "profile_id": of.profile_id,
        "name": of.name,
        "device_id": DEVICE,
        "state": c.ScanState.IDLE,
        "started_at": moment,
        "changed_at": moment,
    }
    return c.ScanJob(**{**fields, **changes})


class Air:
    """The radio of one scan, and everything that the scan says."""

    def __init__(
        self,
        *stations,
        noise_dbfs=-80.0,
        rate=RATE,
        real=False,
        own_dbfs=None,
        tune_s=0.07,
        offers=None,
        seed=1,
    ):
        self.stations = list(stations)
        #: The power of the noise in the whole band, also as a function of the time.
        self.noise_dbfs = noise_dbfs if callable(noise_dbfs) else lambda _: noise_dbfs
        self.rate = rate
        self.real = real
        #: What the radio makes at its middle by itself.
        self.own_dbfs = own_dbfs
        self.tune_s = tune_s
        self.offer = offers or offer()
        self.random = np.random.default_rng(seed)
        self.now = 0.0
        #: How far the clock of the machine with the radio is ahead.
        self.ahead_s = 0.0
        self.has = False
        self.taken = 0
        self.centres = []
        #: ``(time, what)``: a wish, news of the radio, or a function to call.
        self.plans = []
        #: Refusals of the orders to come: a code or ``None`` for each.
        self.refusals = {"take": [], "tune": []}
        #: Numbers of lines that get lost, and of those that have a hole.
        self.lost, self.holed = set(), set()
        self.jobs, self.events = [], []
        #: The events with the time when they were told.
        self.told = []
        self.view = None
        self.lines = 0
        self._settings = configuration(rate)
        self._line = 0
        self._begin = 0.0

    # --- the hands ---

    def clock(self):
        return self.now

    async def take(self):
        self._refuse("take")
        self.taken += 1
        self.has = True

    async def tune(self, centre_hz):
        self.now += self.tune_s
        if not self.has:
            raise c.ContractError("no_lease")
        self._refuse("tune")
        self.centres.append(centre_hz)
        self._settings = msgspec.structs.replace(
            self._settings, run=1, revision=self._settings.revision + 1, centre_hz=centre_hz
        )
        self._begin_lines()
        return self._settings

    def _refuse(self, what):
        code = self.refusals[what].pop(0) if self.refusals[what] else None
        if code is not None:
            raise c.ContractError(code)

    def give(self):
        self.has = False

    def watch(self, view):
        self.view = view
        self._begin_lines()

    def _begin_lines(self):
        self._begin, self._line = self.now + (self.view.settle_s if self.view else 0), 0
        self._meter, self._made, self._fed = Spectrometer(self.rate), [], 0
        if self.view:
            self._meter.watch(1, msgspec.structs.replace(self.view, settle_s=0.0))

    async def next(self, patience_s):
        end = math.inf if patience_s is None else self.now + patience_s
        self.plans.sort(key=lambda one: one[0])
        if self.has and self._settings.centre_hz and self.view:
            seconds = 1 / self.view.frames_per_s
            due = self._begin + (self._line + 1) * seconds + 0.005
        else:
            due = math.inf
        first = min(due, end)
        if self.plans and self.plans[0][0] <= first:
            at, what = self.plans.pop(0)
            self.now = max(self.now, at)
            return self._happens(what)
        assert first < math.inf, "the scan waits for ever"
        self.now = max(self.now, first)
        if due > end:
            return None
        number, self._line = self._line, self._line + 1
        self.lines += 1
        return None if number in self.lost else self._frame(number, seconds)

    def _happens(self, what):
        if isinstance(what, RadioIs) and what.blocked is not None:
            self.has = False
        return what() if callable(what) else what

    def tell(self, job):
        self.jobs.append((self.now, job))

    def heard(self, event):
        self.events.append(c.checked(event))
        self.told.append((self.now, event))

    # --- the spectra ---

    def _frame(self, number, seconds):
        view, centre = self.view, self._settings.centre_hz
        begin = self._begin + number * seconds
        if self.real:
            line = self._from_samples(centre, seconds)
            power, looks = line.power, line.looks
            begin, seconds = self._begin + line.start / self.rate, line.length / self.rate
        else:
            power, looks = self._as_worked_out(view, centre, begin, seconds)
        floor, levels = encoded(power.astype(np.float32))
        overload = c.Flag.NONE
        lost = 1000 if number in self.holed else 0
        return c.SpectrumFrame(
            stamp=c.Stamp(
                subscription=1,
                sequence=number,
                time_us=START_US + round((begin + self.ahead_s) * 1e6),
                frequency_hz=centre,
                run=self._settings.run,
                revision=self._settings.revision,
                interval_us=round(seconds * 1e6),
                lost_samples=lost,
                flags=overload | (c.Flag.GAP if lost else c.Flag.NONE),
            ),
            span_hz=self.rate,
            floor_dbfs=floor,
            step_db=0.5,
            noise_dbfs=level_dbfs(noise_floor(power, looks)),
            point_width_hz=shape(view.window, view.size).noise_points * self.rate / view.size,
            levels=levels,
        )

    def _heard(self, centre, begin, seconds):
        """What can be heard of the stations, with the power of each."""
        for one in self.stations:
            share = one.share(begin, begin + seconds)
            if share > 0 and abs(one.hz - centre) < self.rate / 2:
                yield one, share * 10 ** (one.dbfs / 10)
        if self.own_dbfs is not None:
            yield Station(centre, self.own_dbfs), 10 ** (self.own_dbfs / 10)

    def _as_worked_out(self, view, centre, begin, seconds):
        size = view.size
        point, looks = self.rate / size, max(1.0, seconds * self.rate / size)
        widths = shape(view.window, size).noise_points
        noise = 10 ** (self.noise_dbfs(begin) / 10) * widths / size
        power = np.full(size, noise)
        for one, level in self._heard(centre, begin, seconds):
            place = (one.hz - centre) / point + size / 2
            if one.width_hz:
                first = max(0, math.ceil(place - one.width_hz / point / 2))
                last = min(size, math.floor(place + one.width_hz / point / 2) + 1)
                power[first:last] += level * widths / (one.width_hz / point)
        power *= self.random.gamma(looks, 1 / looks, size)
        for one, level in self._heard(centre, begin, seconds):
            if not one.width_hz:
                # The main lobe of the window, near enough.
                place = (one.hz - centre) / point + size / 2
                points = np.arange(max(0, int(place) - 3), min(size, int(place) + 5))
                power[points] += level * np.exp(-0.5 * ((points - place) / 0.8) ** 2)
        return power, looks

    def _from_samples(self, centre, seconds):
        while not self._made:
            samples = self._samples(centre, round(seconds * self.rate))
            self._made += [line for _, line in self._meter.feed(samples)]
        return self._made.pop(0)

    def _samples(self, centre, count):
        begin, seconds = self._begin + self._fed / self.rate, count / self.rate
        times = begin + np.arange(count) / self.rate
        self._fed += count
        noise = self.random.normal(0, math.sqrt(0.5), (count, 2)) @ np.array([1, 1j])
        total = noise * 10 ** (self.noise_dbfs(begin) / 20)
        for one, _ in self._heard(centre, begin, seconds):
            level = 10 ** (one.dbfs / 20)
            if one.width_hz:
                # Speech is different, but this is as wide.
                wide = self.random.normal(0, math.sqrt(0.5), (count, 2)) @ np.array([1, 1j])
                turned = np.fft.fft(wide)
                turned[abs(np.fft.fftfreq(count, 1 / self.rate)) > one.width_hz / 2] = 0
                wave = np.fft.ifft(turned) * math.sqrt(self.rate / one.width_hz)
            else:
                wave = np.ones(count)
            on = np.zeros(count)
            for a, b in one.on:
                on[(times >= a) & (times < b)] = level
            total = total + on * wave * np.exp(2j * np.pi * (one.hz - centre) * times)
        return total.astype(np.complex64)

    # --- the scan ---

    def run(self, of, *, stop_at=None, known=(), job=None, tells_offer=True, lockouts=()):
        """Let a scan run to its end. Gives the last record of each signal."""
        begin = Begin(
            job=job or a_job(of),
            work=Work(
                profile=of, places=known, lockouts=lockouts, configuration=configuration(self.rate)
            ),
            number=1,
        )
        job_id = begin.job.job_id
        if tells_offer:
            self.plans.append((0.0, RadioIs(job_id=job_id, capabilities=self.offer)))
        if stop_at is not None:
            self.plans.append((stop_at, Wish(job_id=job_id, action=ScanAction.STOP)))
        self.scan = Scan(begin, self)
        asyncio.run(self.scan.run())
        return self.last_records()

    def last_records(self):
        return list({one.event_id: one for one in self.events}.values())

    @property
    def job(self):
        return self.jobs[-1][1]

    def states(self):
        """The states one after the other, each once."""
        return [
            (str(state), reason)
            for (state, reason), _ in itertools.groupby(
                (job.state, job.reason) for _, job in self.jobs
            )
        ]


def seconds_of(event):
    return (event.last_heard_at - event.started_at).total_seconds()


def since_start(moment):
    return moment.timestamp() - START_US / 1e6
