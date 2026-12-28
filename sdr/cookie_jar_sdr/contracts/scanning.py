"""Scan profiles and scan jobs (contract v1).

The scanner is a service of its own. A console starts and stops jobs and shows
them; it never moves a scan along.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Final

from msgspec import Meta

from . import ids
from .base import Code, Contract, Count, Dbfs, Hertz, Name, Part, Seconds, Share, UtcTime, Width
from .catalogue import BookmarkId, ReceiveMode
from .devices import DeviceId
from .streaming import AudioChannel

ProfileId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.PROFILE))]
JobId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.JOB))]

#: As many channels can a range have. More would take longer than anybody waits.
MOST_CHANNELS: Final = 100_000

#: Why a job is in its state, besides the error codes. Like those they are never renamed.
REASONS: Final[dict[str, str]] = {
    "taken_by_person": "A person has the radio. The scan goes on when it is free again.",
    "taken_by_decoder": "A decoder has the radio. The scan goes on when it is free again.",
    "paused": "Somebody has paused the scan.",
    "stopped": "Somebody has stopped the scan.",
    "priority": "A priority channel is looked at.",
    "no_scanner": "The scanner does not run. The scan goes on when it does.",
}


class ScanMode(StrEnum):
    """What a scan walks through."""

    BOOKMARKS = "bookmarks"
    #: Channel by channel through ranges, in fixed steps.
    RANGE = "range"
    #: Window by window: the spectrum of each one is searched for signals.
    ACTIVITY = "activity"


class Threshold(StrEnum):
    """What a level is compared with."""

    ABOVE_NOISE = "above_noise"
    FIXED = "fixed"


class Resume(StrEnum):
    """What ends a hold on a signal."""

    SILENCE = "silence"
    TIME = "time"
    PERSON = "person"


class ScanRange(Part, frozen=True, kw_only=True):
    """A range to scan."""

    low_hz: Hertz
    high_hz: Hertz
    #: For :attr:`ScanMode.RANGE` only: the first channel is at ``low_hz``, the next one
    #: so much higher.
    step_hz: Width | None = None
    mode: ReceiveMode = ReceiveMode.NFM
    #: The width of a channel. In a search for activity it is what is expected of a
    #: signal: what lies closer together than this is one.
    bandwidth_hz: Width = 12_500

    def __post_init__(self) -> None:
        if self.high_hz <= self.low_hz:
            raise ValueError("a range must end after it begins")
        if self.channels > MOST_CHANNELS:
            raise ValueError("a range has too many channels")

    @property
    def channels(self) -> int:
        """How many there are, if it is walked through in steps."""
        return (self.high_hz - self.low_hz) // self.step_hz + 1 if self.step_hz else 0


class Lockout(Part, frozen=True, kw_only=True):
    """A stretch that the scan passes over."""

    low_hz: Hertz
    high_hz: Hertz

    def __post_init__(self) -> None:
        if self.high_hz < self.low_hz:
            raise ValueError("a lockout ends before it begins")


class Detection(Part, frozen=True, kw_only=True):
    """When something counts as a signal."""

    threshold: Threshold = Threshold.ABOVE_NOISE
    #: Decibels above the noise floor that open a detection, in one point of the spectrum.
    above_noise_db: Annotated[float, Meta(ge=1, le=100)] = 10.0
    #: The level of a whole signal that opens a detection when the threshold is fixed. It
    #: is the one that is told of a signal, and does not depend on the spectrum.
    fixed_dbfs: Dbfs | None = None
    #: How far below the opening level the signal must fall to end.
    hysteresis_db: Annotated[float, Meta(ge=0, le=40)] = 3.0
    #: The noise floor is measured in every spectrum. Only where a signal can fill all
    #: that the radio hears at once, a rise could be either, and there the floor rises no
    #: faster than with this time constant.
    noise_time_s: Annotated[float, Meta(ge=0.1, le=600)] = 5.0
    #: Anything narrower is not reported. That leaves out the lines that a radio makes
    #: itself, and also every station whose carrier is silent for a moment.
    narrowest_hz: Width | None = None

    def __post_init__(self) -> None:
        if (self.threshold is Threshold.FIXED) != (self.fixed_dbfs is not None):
            raise ValueError("a fixed level is given exactly when the threshold is fixed")


class Timing(Part, frozen=True, kw_only=True):
    """How long the scan spends on what."""

    #: Extra wait after the radio has confirmed a frequency.
    settle_s: Annotated[float, Meta(ge=0, le=5)] = 0.02
    #: Time of listening before a place counts as empty. A signal is found as soon as it
    #: is there.
    measure_s: Annotated[float, Meta(ge=0.01, le=60)] = 0.1
    #: Longest stay on one signal. ``None`` stays for as long as it lasts. A signal that
    #: goes on for longer does not hold the scan again before it has been away.
    hold_limit_s: Annotated[float, Meta(ge=0.1, le=86_400)] | None = 30.0
    #: Silence, or time, after which the scan goes on. Zero with
    #: :attr:`Resume.TIME` notes a signal and does not stay at all, and with
    #: :attr:`Resume.SILENCE` it stays until the first spectrum without the signal.
    resume_after_s: Annotated[float, Meta(ge=0, le=3_600)] = 2.0
    resume: Resume = Resume.SILENCE


class PriorityChannel(Part, frozen=True, kw_only=True):
    """A channel that is looked at again and again between the others."""

    bookmark_id: BookmarkId
    every_s: Annotated[float, Meta(ge=0.5, le=3_600)]


class ScanProfile(Contract, frozen=True, kw_only=True):
    """What to scan and how."""

    profile_id: ProfileId
    name: Name
    mode: ScanMode
    ranges: Annotated[tuple[ScanRange, ...], Meta(max_length=64)] = ()
    bookmarks: Annotated[tuple[BookmarkId, ...], Meta(max_length=1000)] = ()
    priority: Annotated[tuple[PriorityChannel, ...], Meta(max_length=16)] = ()
    lockouts: Annotated[tuple[Lockout, ...], Meta(max_length=500)] = ()
    detection: Detection = Detection()
    timing: Timing = Timing()
    #: Start again at the end. Otherwise the job completes after one round.
    repeat: bool = True
    created_at: UtcTime
    changed_at: UtcTime

    def __post_init__(self) -> None:
        if self.mode is ScanMode.BOOKMARKS:
            if not self.bookmarks or self.ranges:
                raise ValueError("a bookmark scan has bookmarks and no ranges")
            return
        if not self.ranges or self.bookmarks:
            raise ValueError("a range or activity scan has ranges and no bookmarks")
        stepped = self.mode is ScanMode.RANGE
        if any((r.step_hz is not None) != stepped for r in self.ranges):
            raise ValueError("a step is given exactly for a range scan")
        if sum(r.channels for r in self.ranges) > MOST_CHANNELS:
            raise ValueError("the ranges have too many channels")


class ScanState(StrEnum):
    """The states of a scan job. A pause is a hold with the reason ``paused``."""

    IDLE = "idle"
    LOADING = "loading_profile"
    ACQUIRING = "acquiring_receiver"
    TUNING = "tuning"
    SETTLING = "settling"
    MEASURING = "measuring"
    DETECTED = "signal_detected"
    HOLDING = "holding"
    RESUMING = "resuming"
    COMPLETED = "completed"
    FAILED = "failed"

    @property
    def ended(self) -> bool:
        """Whether nothing follows."""
        return self in (ScanState.COMPLETED, ScanState.FAILED)


class ScanJob(Contract, frozen=True, kw_only=True):
    """One run of a profile on one radio. It works with the profile as it was when the job
    began."""

    job_id: JobId
    profile_id: ProfileId
    #: That of the profile when the job began.
    name: Name
    device_id: DeviceId
    state: ScanState
    #: Why the job is in this state, when the state alone does not say: an error code or
    #: one of :data:`REASONS`.
    reason: Code | None = None
    position_hz: Hertz | None = None
    #: So many frequencies must the radio be tuned to for one round.
    windows: Count | None = None
    #: The share of everything there was to hear in the last round that was listened to:
    #: of the whole range, and of the whole time. Unless it is one, the scan is not
    #: watching the range, and the console says so.
    heard_share: Share | None = None
    #: Time that the last full round took.
    round_s: Seconds | None = None
    rounds: Count = 0
    signals: Count = 0
    #: The signal that the scan stays with.
    event_id: Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.EVENT))] | None = None
    #: Whether the sound of the signals that it stays with is recorded.
    records: bool = False
    #: What this signal is received as, for whoever listens along. The squelch lies between
    #: the noise and the signal, because the scan stays for a while when that is over.
    channel: AudioChannel | None = None
    started_at: UtcTime
    changed_at: UtcTime
    ended_at: UtcTime | None = None

    def __post_init__(self) -> None:
        if self.state.ended != (self.ended_at is not None):
            raise ValueError("a job has an end exactly when it has ended")
        if self.ended_at is not None and self.ended_at < self.started_at:
            raise ValueError("a job ends before it begins")
