"""Scan profiles and scan jobs (contract v1).

The scanner is a service of its own. A console starts and stops jobs and shows
them; it never moves a scan along.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from msgspec import Meta

from . import ids
from .base import Code, Contract, Count, Dbfs, Hertz, Name, Part, Seconds, Share, UtcTime, Width
from .catalogue import BookmarkId, ReceiveMode
from .devices import DeviceId

ProfileId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.PROFILE))]
JobId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.JOB))]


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
    """A range to scan. ``step_hz`` is for :attr:`ScanMode.RANGE` only."""

    low_hz: Hertz
    high_hz: Hertz
    step_hz: Width | None = None
    mode: ReceiveMode = ReceiveMode.NFM
    bandwidth_hz: Width = 12_500

    def __post_init__(self) -> None:
        if self.high_hz <= self.low_hz:
            raise ValueError("a range must end after it begins")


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
    #: Decibels above the noise floor that open a detection.
    above_noise_db: Annotated[float, Meta(ge=1, le=100)] = 10.0
    #: The level that opens a detection when the threshold is fixed.
    fixed_dbfs: Dbfs | None = None
    #: How far below the opening level the signal must fall to end.
    hysteresis_db: Annotated[float, Meta(ge=0, le=40)] = 3.0
    #: How slowly the noise floor follows, as a time constant.
    noise_time_s: Annotated[float, Meta(ge=0.1, le=600)] = 5.0
    #: Anything narrower is a spur and not reported.
    narrowest_hz: Width = 1_000

    def __post_init__(self) -> None:
        if (self.threshold is Threshold.FIXED) != (self.fixed_dbfs is not None):
            raise ValueError("a fixed level is given exactly when the threshold is fixed")


class Timing(Part, frozen=True, kw_only=True):
    """How long the scan spends on what."""

    #: Extra wait after the radio has confirmed a frequency.
    settle_s: Annotated[float, Meta(ge=0, le=5)] = 0.02
    #: Time of listening before a channel or window is judged.
    measure_s: Annotated[float, Meta(ge=0.01, le=60)] = 0.1
    #: Longest stay on one signal. ``None`` stays for as long as it lasts.
    hold_limit_s: Annotated[float, Meta(ge=0.1, le=86_400)] | None = 30.0
    #: Silence, or time, after which the scan goes on.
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
    """One run of a profile on one radio."""

    job_id: JobId
    profile_id: ProfileId
    device_id: DeviceId
    state: ScanState
    #: Why the job is in this state, when the state alone does not say.
    reason: Code | None = None
    position_hz: Hertz | None = None
    #: Share of the whole range that is heard at any one moment. Unless it is one,
    #: the scan is not watching the range, and the console says so.
    heard_share: Share | None = None
    #: Time that the last full round took.
    round_s: Seconds | None = None
    rounds: Count = 0
    signals: Count = 0
    started_at: UtcTime
    changed_at: UtcTime
    ended_at: UtcTime | None = None

    def __post_init__(self) -> None:
        if self.state.ended != (self.ended_at is not None):
            raise ValueError("a job has an end exactly when it has ended")
        if self.ended_at is not None and self.ended_at < self.started_at:
            raise ValueError("a job ends before it begins")
