"""Scans, and the signals that were heard: the bodies of requests and answers."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from msgspec import Meta

from ..contracts import Lockout, Part, ScanJob, SignalEvent
from ..contracts.activity import EventId
from ..contracts.base import Hertz, SampleRate, UtcTime
from ..contracts.devices import DeviceId
from ..contracts.scanning import JobId, ProfileId
from .radios import Gain, Ppm


class ScanRequest(Part, frozen=True, kw_only=True):
    """Begin to scan with this radio and these settings of it. There is one scan for each
    radio at most. The higher the rate, the more is heard at once."""

    profile_id: ProfileId
    device_id: DeviceId
    sample_rate_sps: SampleRate
    automatic_gain: bool = False
    gain: Gain | None = None
    correction_ppm: Ppm = 0.0

    def __post_init__(self) -> None:
        if self.automatic_gain and self.gain is not None:
            raise ValueError("gain is either automatic or a value")


class ScanAction(StrEnum):
    """What can be asked of a scan that has begun."""

    PAUSE = "pause"
    RESUME = "resume"
    #: Do not stay with this signal any longer.
    SKIP = "skip"
    #: Pass over this from now on, as long as the scan lasts.
    LOCK_OUT = "lock_out"
    STOP = "stop"


class ScanOrder(Part, frozen=True, kw_only=True):
    """Something to do with a scan that has begun."""

    action: ScanAction
    lockout: Lockout | None = None

    def __post_init__(self) -> None:
        if (self.action is ScanAction.LOCK_OUT) != (self.lockout is not None):
            raise ValueError("a lockout is given exactly when something shall be locked out")


class ScanQuery(Part, frozen=True, kw_only=True):
    """Which scans to read, the newest first."""

    before: JobId | None = None
    device_id: DeviceId | None = None
    limit: Annotated[int, Meta(ge=1, le=500)] = 100


class ScanPage(Part, frozen=True, kw_only=True):
    """Scans, the newest first."""

    jobs: tuple[ScanJob, ...]
    #: Give this as ``before`` to read on. Absent at the end.
    next: JobId | None = None


class EventQuery(Part, frozen=True, kw_only=True):
    """Which signals to read, the newest first."""

    before: EventId | None = None
    device_id: DeviceId | None = None
    job_id: JobId | None = None
    low_hz: Hertz | None = None
    high_hz: Hertz | None = None
    #: Those that were heard at this time or after it, and before the other one.
    since: UtcTime | None = None
    until: UtcTime | None = None
    limit: Annotated[int, Meta(ge=1, le=1000)] = 100


class EventPage(Part, frozen=True, kw_only=True):
    """Signals, the newest first."""

    events: tuple[SignalEvent, ...]
    next: EventId | None = None
