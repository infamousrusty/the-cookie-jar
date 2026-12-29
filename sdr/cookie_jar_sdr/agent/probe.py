"""``sdrctl probe``: what a radio does on this machine.

A radio counts as supported when somebody has run this with it. The first steps go the
way that the agent goes, through a process of its own. Only the last one, which measures
how fast the radio changes its frequency, looks at samples itself.

The report is made to be passed on. It names the kind of radio and of machine, and no
serial number, no address, no name of the machine and no frequency that was heard.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import math
import os
import platform
import statistics
import time
from collections.abc import Callable, Mapping
from typing import Final, Literal, NamedTuple

import msgspec

from .. import __version__
from ..contracts import (
    ERROR_CODES,
    ContractError,
    Delivery,
    DeviceCapabilities,
    FoundRadio,
    IdKind,
    ReceiverConfiguration,
    SampleFormat,
    Transport,
    new_id,
)
from ..drivers import Block, Driver, OpenRadio, RadioError, chosen, load
from ..runtime import ConfigError, machine_name
from .pipe import Failed, FromChild, Open, Opened, Status
from .processes import Child

#: More than this share of the samples must not be lost.
_LOST: Final = 0.001
#: A clock that is off by more is none that the correction could put right.
_CLOCK_PPM: Final = 200
#: What a child may take to open a radio, as in the agent.
_OPEN_S: Final = 12.0
#: How soon a radio must play again after it was plugged in.
_BACK_S: Final = 10.0
_WAIT_S: Final = 120.0
_CHANGES: Final = 10
#: So many milliseconds of the new kind in a row are no accident.
_SURE: Final = 10
_SURE_OF_BURSTS: Final = 3
#: Two places differ enough to be told apart in a millisecond: 6 dB.
_DIFFER: Final = 4.0
#: The bands in which there is something to hear almost everywhere, in hertz: radio
#: stations, and what everything without wires uses at home.
_BANDS: Final = (
    range(88_000_000, 108_000_001, 2_000_000),
    range(2_405_000_000, 2_480_000_001, 15_000_000),
)
#: How a number is written in each format: its code, and its middle.
_NUMBERS: Final[dict[SampleFormat, tuple[Literal["B", "b", "h", "f"], float]]] = {
    SampleFormat.CU8: ("B", 127.5),
    SampleFormat.CS8: ("b", 0.0),
    SampleFormat.CS16: ("h", 0.0),
    SampleFormat.CF32: ("f", 0.0),
}


class Wishes(NamedTuple):
    """What the person has asked for."""

    driver: str = ""
    place: str = ""
    minutes: float = 10.0
    #: Without these it takes what fits the driver.
    centre_hz: int | None = None
    sample_rate_sps: int | None = None
    delivery: Delivery | None = None
    spectrum_size: int | None = None
    unplug: bool = True


class _Usual(NamedTuple):
    """What radios with one driver can do for sure."""

    centre_hz: int
    sample_rate_sps: int
    delivery: Delivery


_USUAL: Final = {"espsdr": _Usual(2_440_000_000, 40_000_000, Delivery.BURST)}
_ANY: Final = _Usual(100_000_000, 2_400_000, Delivery.STREAM)


class Report:
    """Says each result at once, so that a crash loses nothing."""

    def __init__(self, say: Callable[[str], None]) -> None:
        self._say = say
        self.failed: list[str] = []
        self.skipped: list[str] = []

    def result(self, step: str, text: str, *, good: bool | None = True) -> None:
        """``None`` is neither good nor bad: it was not tested."""
        mark = {True: "ok    ", False: "FAILED", None: "-     "}[good]
        self._say(f"{mark} {step}: {text}")
        if good is False:
            self.failed.append(step)
        elif good is None:
            self.skipped.append(step)

    def note(self, text: str) -> None:
        """What is worth knowing and is no step."""
        self._say(f"note   {text}")

    def ask(self, text: str) -> None:
        self._say(f"\n>>> {text}\n")

    def end(self, title: str) -> None:
        """The line for the table of radios that work."""
        works = "; ".join(
            f"{word}: {', '.join(steps)}"
            for word, steps in (("failed", self.failed), ("not tested", self.skipped))
            if steps
        )
        today = dt.datetime.now(dt.UTC).date().isoformat()
        machine = f"{machine_name()} {platform.release().split('-')[0]}"
        self._say(f"\n| {today} | {title} | {machine} | {__version__} | {works or 'works'} |")


class _Run:
    """One process with the radio, and what it has said."""

    def __init__(self) -> None:
        self.child: Child | None = None
        self.last: Status | None = None
        self.end: Failed | None = None
        self.overloads = 0
        self.unlocked = False
        self.over = asyncio.Event()

    def _hear(self, _: Child, message: FromChild) -> None:
        if isinstance(message, Status):
            self.last = message
            self.overloads += message.overload
            self.unlocked |= message.locked is False
        elif isinstance(message, Failed):
            self.end = message
            self.over.set()

    async def begin(self, environment: Mapping[str, str], order: Open) -> Opened | Failed:
        self.child = await Child.start(environment, self._hear, "open")
        answer = await self.child.request(order, _OPEN_S)
        return answer if isinstance(answer, Opened | Failed) else Failed(code="radio_failed")

    async def stop(self) -> None:
        if self.child is not None:
            await self.child.stop()


def _why(problem: Failed | RadioError | ContractError) -> str:
    """What went wrong, in our words: see :class:`RadioError`."""
    detail = problem.detail if isinstance(problem, Failed) else str(problem)
    sentence = ERROR_CODES[problem.code]
    return f"{sentence} ({detail})" if detail not in ("", problem.code) else sentence


async def _until(what: Callable[[], bool], patience_s: float) -> float | None:
    """How long it took until this was so, or ``None`` if it never was."""
    began = time.monotonic()
    while not what():
        if time.monotonic() - began > patience_s:
            return None
        await asyncio.sleep(0.02)
    return time.monotonic() - began


class Probe:
    """One radio, step by step."""

    def __init__(self, environment: Mapping[str, str], wishes: Wishes, report: Report) -> None:
        self._environment = environment
        self._wishes = wishes
        self._report = report
        try:
            self._name = wishes.driver or chosen(environment.get("SDR_DRIVERS", ""))[0]
            self._driver: Driver = load(self._name, environment)
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        self._device_id = new_id(IdKind.DEVICE)
        usual = _USUAL.get(self._name, _ANY)
        self._wanted = ReceiverConfiguration(
            device_id=self._device_id,
            run=0,
            revision=0,
            centre_hz=wishes.centre_hz or usual.centre_hz,
            sample_rate_sps=wishes.sample_rate_sps or usual.sample_rate_sps,
            delivery=wishes.delivery or usual.delivery,
            spectrum_size=wishes.spectrum_size,
        )

    def _here(self, radio: FoundRadio) -> FoundRadio | None:
        """The same radio in the same place, if it is there now."""
        return next((r for r in self._driver.find() if r.locator == radio.locator), None)

    def choose(self) -> FoundRadio:
        """The radio that is meant, or a :class:`ContractError`."""
        found = self._driver.find()
        if self._wishes.place:
            found = [radio for radio in found if radio.place == self._wishes.place]
        if len(found) != 1:
            for radio in found:
                self._report.ask(f"--place '{radio.place}' is {radio.model or radio.product}")
            raise ContractError("not_found", f"{len(found)} radios to choose from")
        return found[0]

    def _order(self, radio: FoundRadio) -> Open:
        return Open(
            device_id=self._device_id, driver=self._name, radio=radio, run=1, wanted=self._wanted
        )

    async def run(self) -> bool:
        """Every step. Whether nothing has failed."""
        radio = self.choose()
        report = self._report
        report.result("found", f"{radio.model or radio.product} by {self._name}")
        run, plays, chip = _Run(), False, ""
        try:
            began = time.monotonic()
            opened = await run.begin(self._environment, self._order(radio))
            if isinstance(opened, Failed) and self._fits(opened.capabilities):
                await run.stop()
                run = _Run()
                opened = await run.begin(self._environment, self._order(radio))
            if isinstance(opened, Failed):
                report.result("opened", _why(opened), good=False)
            else:
                plays, chip = True, opened.capabilities.chip
                gains = opened.capabilities.gain
                report.result(
                    "opened",
                    f"{chip or 'chip not known'}, {len(gains.values) if gains else 0} steps of"
                    f" gain, after {time.monotonic() - began:.1f} s",
                )
                await self._play(run)
                if not run.over.is_set():
                    run = await self._pull(run, radio)
        finally:
            await run.stop()
        if "played" in report.failed:
            # The library is used in this process now, and it may be what has crashed.
            report.result("change of frequency", "not tested", good=None)
        elif plays:
            await self._changes(radio)
        kind = ", ".join(word for word in (radio.model or radio.product, chip) if word)
        report.end(f"{kind} | {self._name}")
        return not report.failed

    def _fits(self, offer: DeviceCapabilities | None) -> bool:
        """Take a rate that the radio has, if nobody asked for one and the usual one was
        refused. Whether there is another one now."""
        if offer is None or self._wishes.sample_rate_sps is not None:
            return False
        for mode in offer.modes:
            if mode.delivery is self._wanted.delivery and self._wanted.spectrum_size in mode.sizes:
                rate = mode.sample_rate[-1].high_sps
                changed = rate != self._wanted.sample_rate_sps
                self._wanted = msgspec.structs.replace(self._wanted, sample_rate_sps=rate)
                return changed
        return False

    async def _play(self, run: _Run) -> None:
        """Listen for a while, and count."""
        await _until(lambda: run.last is not None or run.over.is_set(), 5)
        first, used = run.last, _cpu_s(run)
        seconds = self._wishes.minutes * 60
        if first is not None and seconds > 60:
            self._report.ask(f"Listening for {self._wishes.minutes:g} minutes")
        if first is not None:
            await _until(run.over.is_set, seconds)
            before = run.last
            # The next report, so that both ends are the moment of one.
            await _until(lambda: run.last is not before or run.over.is_set(), 3)
        if run.end is not None or first is None or run.last is None:
            why = _why(run.end) if run.end else "no samples"
            self._report.result("played", why, good=False)
            return
        passed = max(1, run.last.counted_ms - first.counted_ms) / 1000
        came = run.last.samples - first.samples
        lost = run.last.dropped + run.last.missing - first.dropped - first.missing
        rate = self._wanted.sample_rate_sps
        if self._wanted.delivery is not Delivery.STREAM:
            # It hears now and then, so nothing can be said about its clock.
            self._report.result(
                "played",
                f"{passed / 60:.1f} minutes at {rate / 1_000_000:g} MS/s, {came} samples in"
                f" single moments and {lost} damaged or left out,"
                f" {_cpu_s(run) - used:.1f} s of processor time",
                good=came > 0,
            )
            return
        ppm = ((came + lost) / passed / rate - 1) * 1_000_000
        self._report.result(
            "played",
            f"{passed / 60:.1f} minutes at {rate / 1_000_000:g} MS/s, {lost} of"
            f" {came + lost} samples lost, {_cpu_s(run) - used:.1f} s of processor time",
            good=lost <= _LOST * (came + lost),
        )
        # Samples come in blocks, a few hundredths of a second early or late.
        doubt = 50_000 / passed
        self._report.result(
            "clock",
            f"{ppm:+.0f} ppm against this machine, give or take {doubt:.0f}",
            good=abs(ppm) <= _CLOCK_PPM + doubt,
        )
        if run.unlocked:
            self._report.result("tuner", "did not hold the frequency", good=False)
        if run.overloads:
            self._report.note(f"the signal was too strong in {run.overloads} seconds")

    async def _pull(self, run: _Run, radio: FoundRadio) -> _Run:
        """Let the person pull the radio out and put it back. The last process of it."""
        report = self._report
        if not self._wishes.unplug or radio.transport is not Transport.USB:
            # A radio in the network has no socket here. It comes back with its server.
            report.result("pulled out and put back", "not tested", good=None)
            return run
        report.ask("Pull the radio out now")
        if await _until(lambda: self._here(radio) is None or run.over.is_set(), _WAIT_S) is None:
            report.result("pulled out and put back", "nobody pulled it", good=None)
            return run
        noticed = await _until(run.over.is_set, 5)
        code = run.end.code if run.end else "nothing"
        report.result(
            "pulled out",
            "not noticed" if noticed is None else f"{code} after {noticed:.1f} s",
            good=noticed is not None and code == "radio_lost",
        )
        await run.stop()
        report.ask("Put it back into the same socket now")
        if await _until(lambda: self._here(radio) is not None, _WAIT_S) is None:
            report.result("put back", "it did not come back", good=False)
            return run
        began = time.monotonic()
        while True:
            # It takes a moment until the system has set it up.
            run = _Run()
            opened = await run.begin(self._environment, self._order(radio))
            if isinstance(opened, Opened) or time.monotonic() - began > _BACK_S:
                break
            await run.stop()
            await asyncio.sleep(0.5)
        if isinstance(opened, Failed):
            report.result("put back", _why(opened), good=False)
            return run
        await _until(lambda: run.last is not None or run.over.is_set(), 5)
        passed = time.monotonic() - began
        plays = run.last is not None and run.last.samples > 0
        report.result(
            "put back", f"plays again after {passed:.1f} s", good=plays and passed <= _BACK_S
        )
        return run

    async def _changes(self, radio: FoundRadio) -> None:
        """How long what was heard before a change still comes after it."""
        try:
            is_one, allowed, old_s = await asyncio.to_thread(self._measure, radio)
        except (RadioError, ContractError) as exc:
            self._report.result("change of frequency", _why(exc), good=False)
            return
        if not old_s:
            self._report.result(
                "change of frequency",
                "cannot be measured, because everything sounds alike here",
                good=None,
            )
            return
        what = "change of frequency" if is_one else "change of gain"
        self._report.result(
            what,
            f"old samples for {statistics.median(old_s) * 1000:.0f} ms, at most"
            f" {max(old_s) * 1000:.0f} ms in {len(old_s)} changes; {allowed * 1000:.0f} ms"
            " are thrown away",
            good=max(old_s) <= allowed,
        )

    def _measure(self, radio: FoundRadio) -> tuple[bool, float, list[float]]:
        """Whether frequencies were compared, the time that is thrown away after a
        change, and how long old samples really came after each."""
        found = self._here(radio)
        if found is None:
            raise RadioError("radio_lost")
        one = self._driver.open(found, self._device_id)
        try:
            gain = one.capabilities.gain
            if gain is None:
                return False, one.capabilities.retune_guard_s, []
            steps = gain.values
            wanted = msgspec.structs.replace(self._wanted, gain=steps[len(steps) // 2])
            one.apply(wanted, None)
            one.start()
            allowed = one.capabilities.retune_guard_s
            ear = _Ear(one, wanted)
            for band in _BANDS:
                levels = {}
                for hertz in filter(one.capabilities.receives, band):
                    one.set_frequency(hertz)
                    levels[hertz] = ear.level()
                if not levels:
                    continue
                loud = max(levels, key=levels.__getitem__)
                calm = min(levels, key=levels.__getitem__)
                if old_s := ear.old_after(one.set_frequency, loud, calm):
                    return True, allowed, old_s
            # A gain goes the same way to the tuner, and changes what is only noise.
            return False, allowed, ear.old_after(one.set_gain, steps[-1], steps[0])
        finally:
            one.close()


def _cpu_s(run: _Run) -> float:
    """The processor time that the process with the radio has used."""
    if run.child is None:
        return 0.0
    try:
        with open(f"/proc/{run.child.pid}/stat", encoding="ascii") as file:
            fields = file.read().rpartition(")")[2].split()
    except OSError:
        return math.nan
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


class _Ear:
    """Hears how strong everything together is, a millisecond or a burst at a time."""

    def __init__(self, radio: OpenRadio, wanted: ReceiverConfiguration) -> None:
        self._radio = radio
        self._rate = wanted.sample_rate_sps
        sample_format = radio.capabilities.mode(wanted).sample_format
        self._numbers = None if sample_format is None else _NUMBERS[sample_format]
        # A serial line carries five bursts a second.
        self._enough, self._sure = (
            (60, _SURE) if wanted.delivery is Delivery.STREAM else (5, _SURE_OF_BURSTS)
        )

    def _next(self) -> list[tuple[float, float]]:
        """End and strength of each part of the next block, if there is one."""
        block = self._radio.read(0.1)
        if block is None:
            return []
        if self._numbers is None or block.finished is not None:
            return [self._drawn(block)]
        code, middle = self._numbers
        numbers = memoryview(block.data).cast("B").cast(code)
        each = min(block.samples, max(1, self._rate // 1000))
        found = []
        for first in range(0, block.samples - each + 1, each):
            # Some hundred numbers say enough about the strength.
            some = numbers[first * 2 : first * 2 + min(400, each * 2)]
            power = sum((value - middle) ** 2 for value in some) / len(some)
            found.append((block.start_us / 1_000_000 + (first + each) / self._rate, power))
        return found

    def _drawn(self, block: Block) -> tuple[float, float]:
        """The same of a spectrum that the radio has worked out."""
        if block.finished is None:
            raise RadioError("radio_failed", "a spectrum without its scale")
        floor, step, spanned, _ = block.finished
        power = sum(10 ** ((floor + step * level) / 10) for level in block.data)
        return block.start_us / 1_000_000 + spanned / self._rate, power

    def level(self) -> float:
        """The usual strength now, when everything old is gone."""
        self._radio.discard()
        powers: list[float] = []
        end = time.monotonic() + 3
        while len(powers) < self._enough:
            if time.monotonic() > end:
                raise RadioError("no_answer", "no samples")
            powers += [power for _, power in self._next()]
        return max(statistics.median(powers), 1e-12)

    def old_after[V](self, change: Callable[[V], None], loud: V, calm: V) -> list[float]:
        """For how long it still sounds as before, after each of some changes. Empty if
        the two sound alike."""
        change(loud)
        high = self.level()
        change(calm)
        low = self.level()
        if high <= _DIFFER * low:
            return []
        border = math.sqrt(high * low)
        return [
            self._until_new(change, value, border, louder=turn % 2 == 0)
            for turn, value in enumerate([loud, calm] * (_CHANGES // 2))
        ]

    def _until_new[V](
        self, change: Callable[[V], None], value: V, border: float, *, louder: bool
    ) -> float:
        change(value)
        done = time.time()
        last, new = done, 0
        while time.time() < done + 3:
            for at, power in self._next():
                if (power > border) is louder:
                    new += 1
                    if new == self._sure:
                        return last - done
                else:
                    last, new = max(last, at), 0
        raise RadioError("no_answer", "the change is not to be heard")


def probe(environment: Mapping[str, str], wishes: Wishes) -> bool:
    """Run every step, and say the results as they come."""
    # What a library writes to the log can contain the serial number of the radio, and
    # whoever copies the report would copy that too. None of it counts as an error.
    environment = {**environment, "SDR_LOG_LEVEL": "ERROR"}
    report = Report(lambda text: print(text, flush=True))
    try:
        return asyncio.run(Probe(environment, wishes, report).run())
    except RadioError as exc:
        # There is no such library, or no search. What follows is part of the report.
        raise ContractError(exc.code, str(exc)) from None
