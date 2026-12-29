"""One scan, from its beginning to its end.

It knows no socket and no real clock: all that it does goes through its :class:`Hands`, and
all that it waits for comes from there. So a test can let hours pass in a moment.
"""

from __future__ import annotations

import logging
import math
from typing import Final, NamedTuple, Protocol

import msgspec

from ..contracts import (
    ContractError,
    DeviceCapabilities,
    Lockout,
    ReceiverConfiguration,
    Resume,
    ScanJob,
    ScanState,
    SignalEvent,
    SpectrumFrame,
    SpectrumView,
    checked,
    now,
)
from ..interface.scans import ScanAction
from ..link.scans import Begin, RadioIs, Wish
from .detect import (
    Bar,
    Found,
    Line,
    NoiseFloor,
    decibels,
    is_trace,
    loudest_of,
    power_of,
    search,
    share_of,
    still_z,
)
from .machine import step
from .plan import ASIDE, Channel, Look, Plan, Stretch, gap_s, make_plan
from .signals import OCCUPIED, News, Signal

log = logging.getLogger(__name__)

#: Refusals that will not pass by themselves.
_HOPELESS: Final = frozenset(
    {"out_of_range", "not_offered", "not_found", "bad_record", "too_many", "nothing_to_scan"}
)
#: How long to wait before the radio is asked for again, at first and at most.
_WAIT_S: Final = 1.0
_WAIT_AT_MOST_S: Final = 30.0
#: Whoever gives a radio back may want it again at once, such as a page that is loaded anew.
_GRACE_S: Final = 2.0
#: A spectrum that is late by more than this does not come.
_LATE_S: Final = 3.0
#: For at least so long, or for two rounds, a signal goes on while the scan is elsewhere,
#: and for so long while it has no radio or is paused.
_KEEP_S: Final = 60.0
_KEEP_AWAY_S: Final = 10.0
#: If the time of the spectra and ours come apart by more, somebody has set a clock.
_STEP_S: Final = 5.0
#: A signal that goes on is told of again after this time.
_TELL_AGAIN_US: Final = 60_000_000
#: About so long takes it to tune a radio.
_TUNING_S: Final = 0.2
#: More signals at a time are not followed.
_MOST_SIGNALS: Final = 1_000
#: So many times as long as it should does a place get, where samples are lost.
_TRIES: Final = 3
#: After so many rounds at most the radio is asked again whether what it hears at its
#: middle is its own.
_MOST_ROUNDS: Final = 64
#: And at once if it becomes louder by this.
_LOUDER_DB: Final = 6.0
#: A signal belongs to a stretch if its middle is not farther outside of it than this part
#: of its width.
_BESIDE: Final = 1 / 8
#: What is heard within this part of a known channel is what is known already.
_WITHIN: Final = 0.45
#: And that much of a station, or of a channel, is more than its edge.
_GOOD_PART: Final = 1 / 4


class Hands(Protocol):
    """What a scan can do, and how it hears of what happens."""

    def clock(self) -> float:
        """Seconds on a clock that does not jump."""

    async def take(self) -> None:
        """Reserve the radio and keep it, or raise the refusal."""

    async def tune(self, centre_hz: int) -> ReceiverConfiguration:
        """Tune it, and give the settings in force, or raise the refusal."""

    def give(self) -> None:
        """The radio is not needed any more."""

    def watch(self, view: SpectrumView) -> None:
        """Wish for this spectrum of the radio."""

    async def next(self, patience_s: float | None) -> SpectrumFrame | Wish | RadioIs | None:
        """What happens next, or ``None`` if nothing does within this time."""

    def tell(self, job: ScanJob) -> None:
        """This is how the scan is now."""

    def heard(self, event: SignalEvent) -> None:
        """This is what there is to say about a signal now."""


class _Stopped(Exception):
    """Somebody has stopped the scan."""


class _Interrupted(Exception):
    """What was going on does not go on: a pause, or another plan."""


class _Taken(Exception):
    """The radio is not there any more, or somebody else has it. The text is the reason."""


class _Round:
    """What was listened to since the last round has ended."""

    def __init__(self, begin_us: int | None = None) -> None:
        self.begin_us = begin_us
        self.end_us = begin_us
        self._listened = 0.0
        #: Something was not heard in the meantime.
        self.broken = False

    def add(self, line: Line, look: Look, *, follows: bool) -> None:
        """``follows`` says that nothing lies between this line and the one before."""
        if self.begin_us is None:
            self.begin_us = line.start_us
        else:
            self.broken |= not follows
        self.broken |= line.heard_us < line.end_us - line.start_us
        self.broken |= look.heard_hz < look.wanted_hz
        self.end_us = line.end_us
        self._listened += line.heard_us * look.heard_hz

    def share(self, wanted_hz: int) -> float:
        """The part of all there was that was heard. It is one only if nothing was missed."""
        if not self.broken:
            return 1.0
        whole = ((self.end_us or 0) - (self.begin_us or 0)) * wanted_hz
        return min(0.999, self._listened / whole) if whole > 0 else 0.0

    @property
    def seconds(self) -> float:
        return max(0, (self.end_us or 0) - (self.begin_us or 0)) / 1e6


class _Own(NamedTuple):
    """What a radio makes at its middle by itself."""

    dbfs: float
    #: Up to which round this is believed, and for how many rounds it is.
    until: int
    rounds: int


class Scan:
    """Call :meth:`run` once."""

    def __init__(self, begin: Begin, hands: Hands) -> None:
        self.job = msgspec.structs.replace(begin.job, state=ScanState.IDLE, reason=None)
        self._hands = hands
        self._work = begin.work
        self._profile = begin.work.profile
        self._lockouts: list[Lockout] = list(begin.work.lockouts)
        self._offer: DeviceCapabilities | None = None
        #: Why the radio cannot be had, as far as that is known.
        self._blocked: str | None = None
        self._trouble: str | None = None
        #: How long to wait after the next refusal, and until when after the last one.
        self._wait_s = _WAIT_S
        self._again_at = hands.clock()
        # One that was paused before a restart is paused after it.
        self._paused = begin.job.state is ScanState.HOLDING and begin.job.reason == "paused"
        #: The signal that the scan stays with, unless a person ends that.
        self._held: Signal | None = None
        self._plan: Plan
        self._place = 0
        #: When each priority channel is due.
        self._due: list[float] = []
        #: The settings that the radio has confirmed, and its frequency.
        self._tuned: tuple[int, int] | None = None
        self._centre_hz: int | None = None
        self._settled = 0.0
        #: The number of the last line since the radio was tuned, and what was judged there.
        self._last: int | None = None
        self._judged: Look | None = None
        #: How far the time of the spectra is ahead of our clock, in seconds.
        self._ahead: float | None = None
        self._reason: str | None = None
        self._floors: dict[int, NoiseFloor] = {}
        self._signals: list[Signal] = []
        self._count = self.job.signals
        self._round = _Round()
        #: How loud it is at the middle of the radio, if something is there.
        self._doubt: float | None = None
        #: Places that are better heard from aside, and those where the middle of the radio
        #: has a signal of its own.
        self._aside: set[int] = set()
        self._own: dict[int, _Own] = {}

    # --- from beginning to end ---

    async def run(self) -> None:
        """Scan until the profile or a person ends it, or until it cannot go on."""
        end, reason = ScanState.COMPLETED, None
        try:
            self._to(ScanState.LOADING)
            self._make_plan()
            await self._go_on()
        except _Stopped:
            reason = "stopped"
        except ContractError as exc:
            log.warning("the scan %s cannot go on: %s", self.job.job_id, exc)
            end, reason = ScanState.FAILED, exc.code
        except Exception:
            log.exception("the scan %s", self.job.job_id)
            end, reason = ScanState.FAILED, "internal_error"
        self._leave()
        for signal in list(self._signals):
            self._end_signal(signal)
        self._hands.give()
        self._to(end, reason, ended_at=max(now(), self.job.started_at))

    async def _go_on(self) -> None:
        """Round after round, and from the same place after each interruption."""
        while True:
            self._held = None
            try:
                if self._paused:
                    await self._stay_paused()
                elif self.job.state in (ScanState.DETECTED, ScanState.HOLDING):
                    self._to(ScanState.RESUMING)
                if self._trouble is not None or self._blocked is not None:
                    await self._wait_for_radio()
                if self._centre_hz is None:
                    await self._acquire()
                while self._place < len(self._plan.looks):
                    await self._see_to_priority()
                    await self._visit(self._plan.looks[self._place])
                    self._place += 1
                self._place = 0
                self._end_round()
                if not self._profile.repeat:
                    return
            except _Interrupted:
                self._reason = None
            except _Taken as news:
                self._reason, self._trouble = None, str(news)
                self._leave()
            except ContractError as exc:
                if exc.code in _HOPELESS:
                    raise
                self._reason, self._trouble = None, exc.code
                self._again_at = self._hands.clock() + self._wait_s
                self._wait_s = min(_WAIT_AT_MOST_S, 2 * self._wait_s)
                self._leave()

    def _to(
        self,
        state: ScanState,
        reason: str | None = None,
        signal: Signal | None = None,
        **more: object,
    ) -> None:
        """Go into a state, if it can follow, and tell of it. ``signal`` is the one that the
        scan stays with from now on."""
        if signal is not None:
            more |= {
                "position_hz": signal.frequency_hz,
                "event_id": signal.event_id,
                "channel": signal.channel,
            }
        elif state is not ScanState.HOLDING or reason is not None:
            more |= {"event_id": None, "channel": None}
        reason = reason or self._reason
        step(self.job.state, state)
        job = msgspec.structs.replace(
            self.job, state=state, reason=reason, signals=self._count, **more
        )
        if job != self.job:
            # What makes no sense ends this scan here, and not the connection of all of them.
            self.job = checked(msgspec.structs.replace(job, changed_at=max(now(), job.started_at)))
            self._hands.tell(self.job)

    def _make_plan(self) -> None:
        self._plan = plan = make_plan(
            self._profile,
            self._work.places,
            self._work.configuration,
            self._offer,
            self._lockouts,
        )
        before = self.job.position_hz
        self._place = (
            min(range(len(plan.looks)), key=lambda i: abs(plan.looks[i].centre_hz - before))
            if before is not None
            else 0
        )
        self._due = [self._hands.clock()] * len(plan.priority)
        self._round, self._aside, self._own = _Round(), set(), {}
        everywhere = (*plan.looks, *(look for look, _ in plan.priority))
        for signal in list(self._signals):
            if plan.locked.reaches(*signal.core) or not any(
                _is_in(signal, look) for look in everywhere
            ):
                self._end_signal(signal)
        if self._centre_hz is not None:
            self._hands.watch(plan.view)
        self.job = msgspec.structs.replace(
            self.job, windows=len(plan.looks), heard_share=None, round_s=None
        )

    # --- what happens ---

    async def _next(self, patience_s: float | None) -> SpectrumFrame | None:
        """The next spectrum, unless something else happens or nothing does."""
        if self._signals:
            left = max(0.0, self._first_end() - self._hands.clock())
            patience_s = left if patience_s is None else min(patience_s, left)
        happening = await self._hands.next(patience_s)
        self._end_unheard()
        if isinstance(happening, Wish):
            self._wish(happening)
        elif isinstance(happening, RadioIs):
            self._radio_is(happening)
        elif happening is not None:
            return happening
        return None

    def _wish(self, wish: Wish) -> None:
        if wish.action is ScanAction.STOP:
            raise _Stopped
        if wish.action is ScanAction.PAUSE:
            self._paused = True
            raise _Interrupted
        if wish.action is ScanAction.LOCK_OUT and wish.lockout is not None:
            self._lockouts.append(wish.lockout)
            self._make_plan()
            raise _Interrupted
        if wish.action is ScanAction.RESUME and self._paused:
            self._paused = False
        elif wish.action in (ScanAction.RESUME, ScanAction.SKIP):
            meant = self._held
            if wish.event_id is not None:
                meant = next((one for one in self._signals if one.event_id == wish.event_id), None)
            if meant is not None:
                # Whatever interrupts the scan now, it does not come back to this one.
                meant.had = True

    def _radio_is(self, news: RadioIs) -> None:
        self._blocked = news.blocked
        is_first, self._offer = self._offer is None, news.capabilities or self._offer
        if news.blocked is not None and self._centre_hz is not None:
            raise _Taken(news.blocked)
        if is_first and self._offer is not None:
            # So far the plan was a guess.
            self._make_plan()
            raise _Interrupted

    async def _stay_paused(self) -> None:
        """Do nothing until somebody wants the scan to go on."""
        self._leave_place()
        while self._paused:
            self._to(ScanState.HOLDING, "paused")
            try:
                await self._next(None)
            except _Taken:
                # That matters once the scan goes on.
                self._leave()
        self._to(ScanState.RESUMING)

    # --- the radio ---

    async def _wait_for_radio(self) -> None:
        """Until there is a reason to believe that it can be had."""
        was_blocked = False
        while True:
            self._to(ScanState.ACQUIRING, self._blocked or self._trouble)
            if self._blocked is not None:
                was_blocked = True
                await self._next(None)
                continue
            if was_blocked:
                was_blocked = False
                self._again_at = max(self._again_at, self._hands.clock() + _GRACE_S)
            left = self._again_at - self._hands.clock()
            if left <= 0:
                break
            await self._next(left)
        self._trouble = None

    async def _acquire(self) -> None:
        self._to(ScanState.ACQUIRING)
        await self._hands.take()
        self._hands.watch(self._plan.view)
        await self._tune(self._from_here(self._plan.looks[self._place]))

    async def _tune(self, look: Look) -> None:
        """Tune to this place, unless the radio is there already."""
        if self._centre_hz == look.centre_hz:
            if self.job.state is ScanState.HOLDING:
                # The radio stays, and something else is judged.
                self._to(ScanState.RESUMING)
            return
        self._leave_place()
        self._to(ScanState.TUNING, position_hz=look.centre_hz)
        settings = await self._hands.tune(look.centre_hz)
        self._tuned, self._centre_hz = (settings.run, settings.revision), look.centre_hz
        self._settled = self._hands.clock() + self._profile.timing.settle_s
        self._last = None
        self._to(ScanState.SETTLING)

    def _leave_place(self) -> None:
        """What is heard now goes on, and nobody listens."""
        for signal in self._signals:
            if self._round.end_us is not None and signal.last_us == self._round.end_us:
                signal.cut_end = True

    def _leave(self) -> None:
        """The radio is not ours any more, or not needed."""
        self._leave_place()
        self._tuned = self._centre_hz = None

    async def _line(self) -> Line:
        """The next spectrum from this place."""
        clock, state = self._hands.clock, ScanState
        view = self._plan.view
        end = clock() + view.settle_s + 1 / view.frames_per_s + _LATE_S
        while (left := end - clock()) > 0:
            if self.job.state is state.SETTLING and clock() < self._settled:
                left = min(left, self._settled - clock())
            elif self.job.state in (state.SETTLING, state.RESUMING):
                self._to(state.MEASURING)
            frame = await self._next(left)
            # Only what was heard with the settings that the scan has chosen says something.
            if frame and (frame.stamp.run, frame.stamp.revision) == self._tuned:
                if self.job.state is state.SETTLING:
                    self._to(state.MEASURING)
                self._wait_s = _WAIT_S
                return Line(frame)
        raise ContractError("no_answer")

    # --- a place ---

    def _from_here(self, look: Look) -> Look:
        """The look as it was found to be best."""
        return self._from_aside(look) if look.centre_hz in self._aside else look

    def _from_aside(self, look: Look) -> Look:
        """The same places, with the middle of the radio at another one."""
        aside = round(ASIDE * self._work.configuration.sample_rate_sps)
        for centre in (look.centre_hz + aside, look.centre_hz - aside):
            if self._offer is None or self._offer.tunes(centre):
                return look._replace(centre_hz=centre)
        return look

    async def _visit(self, look: Look) -> None:
        """Listen to a place, and stay with what is there."""
        here = self._from_here(look)
        await self._listen(here)
        dbfs, own = self._doubt, self._own.get(here.centre_hz)
        if dbfs is None:
            return
        if own and self.job.rounds < own.until and dbfs < own.dbfs + _LOUDER_DB:
            return
        # Something is where the radio is tuned to. Is it there if the radio is not?
        there = look if look.centre_hz in self._aside else self._from_aside(look)
        if there.centre_hz == here.centre_hz:
            return
        since_us = self._round.end_us or 0
        await self._listen(there)
        if any(
            one.low_hz <= here.centre_hz <= one.high_hz and one.last_us > since_us
            for one in self._signals
        ):
            # It is real, and heard better from there.
            self._aside ^= {look.centre_hz}
        else:
            rounds = min(_MOST_ROUNDS, 2 * own.rounds if own else 1)
            self._own[here.centre_hz] = _Own(dbfs, self.job.rounds + rounds, rounds)

    async def _listen(self, look: Look) -> None:
        await self._tune(look)
        self._doubt = None
        lines, tries = 0, _TRIES * self._plan.lines
        while lines < self._plan.lines and tries:
            line = await self._line()
            self._hear(look, line)
            signal = self._worth_a_stay(look, line)
            if signal is not None:
                await self._stay(look, line, signal)
                return
            lines, tries = lines + line.whole, tries - 1

    async def _see_to_priority(self) -> None:
        """Look at the channels that come before all others, if it is time."""
        for number, (look, every_s) in enumerate(self._plan.priority):
            if self._reason is None and self._hands.clock() >= self._due[number]:
                if self._held is None or not _is_in(self._held, look):
                    self._reason = "priority"
                    await self._visit(look)
                    self._reason = None
                self._due[number] = self._hands.clock() + every_s

    def _end_round(self) -> None:
        share, seconds = self._round.share(self._plan.wanted_hz), self._round.seconds
        self._round = _Round(self._round.end_us)
        rounds = self.job.rounds + 1
        self._to(self.job.state, heard_share=share, round_s=seconds, rounds=rounds)

    # --- signals ---

    def _hear(self, look: Look, line: Line) -> None:
        """Judge a line."""
        self._look_at_clock(line)
        if look != self._judged:
            self._judged, self._last = look, None
        follows = line.whole and self._last is not None and line.sequence == self._last + 1
        self._last = line.sequence
        self._round.add(line, look, follows=follows)
        level = self._floor(look, line).follow(line, self._profile.detection)
        for signal in [one for one in self._signals if _is_in(one, look)]:
            self._go_on_with(signal, line, level, follows=follows)
        if max(line.levels) < level.opens:
            return
        for place in self._news(look, line, level):
            if len(self._signals) >= _MOST_SIGNALS:
                break
            signal = Signal(line, level, place, self._hands.clock())
            # It can have begun long before anybody listened.
            signal.cut_start = not follows
            self._signals.append(signal)
            self._count += 1
            self._hands.heard(signal.record(self.job))

    def _floor(self, look: Look, line: Line) -> NoiseFloor:
        """The noise at this place."""
        floor = self._floors.get(look.centre_hz)
        if floor is None:
            plan = self._plan
            spectra = max(1.0, gap_s(self._profile.timing) * plan.view.frames_per_s)
            floor = self._floors[look.centre_hz] = NoiseFloor(
                self._profile.detection.noise_time_s,
                narrow=plan.narrow,
                still=still_z(spectra * plan.widest_hz / line.point_hz),
            )
        return floor

    def _look_at_clock(self, line: Line) -> None:
        """If somebody has set the clock of the machine with the radio, nothing from before
        can be compared with what comes now."""
        ahead = line.end_us / 1e6 - self._hands.clock()
        before, self._ahead = self._ahead, ahead
        if before is None or abs(ahead - before) < _STEP_S:
            return
        log.info("the scan %s: the clock of the radio has jumped", self.job.job_id)
        for signal in list(self._signals):
            self._end_signal(signal, cut=True)
        self._last, self._round = None, _Round()
        self._round.broken = True

    def _go_on_with(self, signal: Signal, line: Line, level: Bar, *, follows: bool) -> None:
        """Whether a known signal is still there."""
        if signal.is_hidden(line):
            self._suspect(line)
        elif signal.is_on(line, level):
            if not follows:
                signal.here_at = self._hands.clock()
            signal.add(line, level, self._hands.clock())
            if line.end_us - signal.told_us >= _TELL_AGAIN_US:
                self._hands.heard(signal.record(self.job))
        elif line.end_us - signal.last_us >= gap_s(self._profile.timing) * 1e6:
            self._end_signal(signal)

    @property
    def _keep_s(self) -> float:
        """For so long a signal goes on although nobody hears whether it does."""
        if self._paused or self._centre_hz is None:
            return _KEEP_AWAY_S
        view, timing = self._plan.view, self._profile.timing
        round_s = len(self._plan.looks) * (
            self._plan.lines / view.frames_per_s + timing.settle_s + _TUNING_S
        )
        return max(_KEEP_S, 2 * round_s, 2 * (self.job.round_s or 0))

    def _first_end(self) -> float:
        """When the first signal ends if none is heard any more."""
        return min(one.heard_at for one in self._signals) + self._keep_s

    def _end_unheard(self) -> None:
        """End what nobody has listened to for a long time."""
        moment, keep_s = self._hands.clock(), self._keep_s
        for signal in [one for one in self._signals if one.heard_at + keep_s <= moment]:
            self._end_signal(signal, cut=True)

    def _end_signal(self, signal: Signal, *, cut: bool = False) -> None:
        """This one is over. ``cut`` says that it was not heard to end."""
        signal.over = True
        signal.cut_end |= cut
        self._signals.remove(signal)
        self._hands.heard(signal.record(self.job))

    def _news(self, look: Look, line: Line, level: Bar) -> list[News]:
        """The signals that nobody knew of."""
        known = {(one.low_hz, one.high_hz) for one in self._signals}
        news: list[News] = []
        for channel in look.channels:
            band = (channel.low_hz, channel.high_hz)
            if band in known:
                continue
            found = loudest_of(line, channel, level)
            if found is not None and self._is_believed(found, line, level):
                width_hz = channel.high_hz - channel.low_hz
                there = search(line, level, width_hz)
                if not is_trace(line, found, there, width_hz) and self._is_in_its_channel(
                    look, channel, line, found, there
                ):
                    news.append(News(*band, band, channel.mode, width_hz, channel.frequency_hz))
        for stretch, found in self._searched(look, line, level):
            loudest = line.hertz(found.loudest)
            if any(low <= loudest <= high for low, high in known):
                continue
            if self._is_believed(found, line, level):
                middle, core = found.middle_hz(line), _core(found.middle_hz(line), stretch.width_hz)
                half = max(stretch.width_hz, (found.last - found.first + 4) * line.point_hz) / 2
                news.append(
                    News(middle - half, middle + half, core, stretch.mode, stretch.width_hz)
                )
        return news

    def _is_in_its_channel(
        self, look: Look, channel: Channel, line: Line, found: Found, there: list[Found]
    ) -> bool:
        """A wide station reaches into the channels beside its own, and where channels
        overlap, it is seen in several of them. It is in the one that is nearest to its
        middle, and stays in the one where it was found. Where they do not overlap, what
        fills a good part of two is reported in both, because it can be two stations."""
        whole = next((one for one in there if one.first <= found.loudest < one.last), found)
        middle = whole.middle_hz(line)
        band = middle, line.hertz(whole.first), line.hertz(whole.last - 1)
        if not _hears(channel, *band):
            return False
        bands = {(one.low_hz, one.high_hz) for one in look.channels}
        for signal in self._signals:
            if (signal.low_hz, signal.high_hz) not in bands:
                # It was found a moment ago, from the tuning beside this one.
                known = _hears(signal, *band)
            else:
                near = _WITHIN * (signal.high_hz - signal.low_hz)
                known = signal.last_us == line.end_us and abs(signal.middle_hz - middle) <= near
            if known:
                return False
        return not any(
            one.low_hz < channel.high_hz
            and one.high_hz > channel.low_hz
            and one.distance(middle) < channel.distance(middle)
            and _hears(one, *band)
            for one in look.channels
        )

    def _searched(self, look: Look, line: Line, level: Bar) -> list[tuple[Stretch, Found]]:
        """What is in the stretches of this look and not locked out. A signal belongs to
        where its middle is."""
        chosen = []
        for width_hz in {one.width_hz for one in look.stretches}:
            for found in search(line, level, width_hz):
                middle, about = found.middle_hz(line), width_hz * _BESIDE
                stretch = next(
                    (
                        one
                        for one in look.stretches
                        if one.width_hz == width_hz
                        and one.low_hz - about <= middle <= one.high_hz + about
                    ),
                    None,
                )
                if stretch is not None and not self._plan.locked.reaches(*_core(middle, width_hz)):
                    chosen.append((stretch, found))
        return chosen

    def _suspect(self, line: Line) -> None:
        """What is at the middle of the radio may be its own."""
        dbfs = line.floor_dbfs + line.step_db * max(line.levels[place] for place in line.centre)
        self._doubt = dbfs if self._doubt is None else max(self._doubt, dbfs)

    def _is_believed(self, found: Found, line: Line, level: Bar) -> bool:
        """Whether this is a signal, and not something that the profile leaves out."""
        whole = power_of(line, line.powers(found.first, found.last), level.noise_dbfs)
        if decibels(whole) < level.whole_opens:
            return False
        if found.is_of_radio(line):
            self._suspect(line)
            return False
        narrowest = self._profile.detection.narrowest_hz
        if narrowest is None:
            return True
        first, last = share_of(line.powers(found.first, found.last), OCCUPIED)
        return (last - first + 1) * line.point_hz >= narrowest

    # --- staying with a signal ---

    def _worth_a_stay(self, look: Look, line: Line) -> Signal | None:
        """The signal to stay with, if there is one: that of the first channel, or the
        strongest one."""
        timing = self._profile.timing
        if timing.resume is Resume.TIME and not timing.resume_after_s:
            return None
        there = [
            one
            for one in self._signals
            if not one.had and one.last_us == line.end_us and _is_in(one, look)
        ]
        if look.channels:
            return min(there, key=lambda one: one.low_hz, default=None)
        return max(there, key=lambda one: one.level, default=None)

    async def _stay(self, look: Look, line: Line, signal: Signal | None) -> None:
        """Listen to one signal after the other until none is left."""
        while signal is not None:
            self._to(ScanState.DETECTED, signal=signal)
            self._to(ScanState.HOLDING)
            line = await self._hold(look, line, signal)
            self._held = None
            self._to(ScanState.RESUMING, position_hz=look.centre_hz)
            signal = self._worth_a_stay(look, line)

    async def _hold(self, look: Look, line: Line, signal: Signal) -> Line:
        """Stay with this signal for as long as the profile wants. Gives the last line."""
        timing, clock = self._profile.timing, self._hands.clock
        # In a search all signals of a place are followed at the same time.
        since = signal.here_at if look.stretches else clock()
        limit_s = math.inf if timing.hold_limit_s is None else timing.hold_limit_s
        if timing.resume is Resume.TIME:
            limit_s = min(limit_s, timing.resume_after_s)
        back_us = line.start_us
        while True:
            # Between two lines the scan can have stayed with a priority channel.
            self._held = signal
            was_away = self.job.state is not ScanState.HOLDING
            if was_away:
                await self._tune(look)
            line = await self._line()
            if was_away:
                back_us = line.start_us
                self._to(ScanState.HOLDING, signal=signal)
            self._hear(look, line)
            if clock() - since + line.length_us / 1e6 >= limit_s:
                signal.had = True
            silent_s = (line.end_us - max(signal.last_us, back_us)) / 1e6
            is_over = signal.over or (
                signal.last_us < line.end_us and silent_s >= timing.resume_after_s
            )
            if signal.had or (timing.resume is Resume.SILENCE and is_over):
                return line
            await self._see_to_priority()


def _is_in(signal: Signal, look: Look) -> bool:
    """Whether a signal is judged at this place."""
    about = max((one.width_hz for one in look.stretches), default=0) * _BESIDE
    return look.low_hz - about <= signal.middle_hz <= look.high_hz + about


def _hears(one: Channel | Signal, middle_hz: float, low_hz: float, high_hz: float) -> bool:
    """Whether a station with this middle, from here to there, is heard in this channel: it
    is in there, or a good part of it is."""
    if one.low_hz <= middle_hz <= one.high_hz:
        return True
    common = min(high_hz, one.high_hz) - max(low_hz, one.low_hz)
    return common >= _GOOD_PART * min(high_hz - low_hz, one.high_hz - one.low_hz)


def _core(middle_hz: float, width_hz: float) -> tuple[float, float]:
    """The inner half of a signal that is about this wide."""
    return middle_hz - width_hz / 4, middle_hz + width_hz / 4
