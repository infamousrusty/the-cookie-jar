"""What the controller and the scanner say to each other, over one WebSocket.

The scanner can do no more than this for a job that it was given: take its radio, tune it,
see its spectrum and give it back. Which radio that is, and with which rate and gain, is
the matter of the controller, and so is who comes first.

**Down** go :class:`Begin`, :class:`Forget`, :class:`Wish`, :class:`RadioIs`,
:class:`Answer` and binary frames, whose subscription is the number of the job.
**Up** go :class:`Take`, :class:`Tune`, :class:`Give`, :class:`View`, :class:`Took`,
:class:`JobIs` and :class:`Heard`.
"""

from __future__ import annotations

from typing import Annotated, Final

from msgspec import Meta

from ..contracts import (
    DeviceCapabilities,
    Lockout,
    Part,
    ReceiverConfiguration,
    ScanJob,
    ScanProfile,
    SignalEvent,
    SpectrumView,
)
from ..contracts.activity import EventId
from ..contracts.base import Code, Hertz, Width
from ..contracts.catalogue import BookmarkId, ReceiveMode
from ..contracts.scanning import JobId
from ..interface.scans import ScanAction
from .media import Numbered
from .nodes import Number, Refusal

SCANNER_PATH: Final = "/scanner"


class Place(Part, frozen=True, kw_only=True):
    """What the scan needs of a bookmark."""

    bookmark_id: BookmarkId
    frequency_hz: Hertz
    mode: ReceiveMode
    bandwidth_hz: Width


class Work(Part, frozen=True, kw_only=True):
    """Everything that a job consists of, as it was when it began. What is changed in the
    catalogue later does not touch it."""

    profile: ScanProfile
    places: Annotated[tuple[Place, ...], Meta(max_length=1016)] = ()
    #: What was locked out since.
    lockouts: Annotated[tuple[Lockout, ...], Meta(max_length=500)] = ()
    #: Rate, gain and correction. The frequency is that of the scan.
    configuration: ReceiverConfiguration


# --- to the scanner ---


class Begin(Part, frozen=True, kw_only=True, tag_field="type", tag="begin"):
    """Work on this from now on, from its beginning."""

    job: ScanJob
    work: Work
    #: Its frames have this number.
    number: Numbered


class Forget(Part, frozen=True, kw_only=True, tag_field="type", tag="forget"):
    """This job is over."""

    job_id: JobId


class Wish(Part, frozen=True, kw_only=True, tag_field="type", tag="wish"):
    """What a person wants of a job."""

    job_id: JobId
    action: ScanAction
    lockout: Lockout | None = None
    #: The signal that the scan stayed with, as far as that person knows. By now it can be on
    #: its way to another one, or have been interrupted.
    event_id: EventId | None = None


class RadioIs(Part, frozen=True, kw_only=True, tag_field="type", tag="radio"):
    """Whether the job can have its radio, told at first and at every change."""

    job_id: JobId
    #: Why not. Absent if it can, or has it.
    blocked: Code | None = None
    #: What it offers, once that is known.
    capabilities: DeviceCapabilities | None = None


class Answer(Part, frozen=True, kw_only=True, tag_field="type", tag="answer"):
    """What came of an order."""

    order: Number
    problem: Refusal | None = None
    #: The settings that are in force, after the radio was tuned.
    configuration: ReceiverConfiguration | None = None


# --- from the scanner ---


class Take(Part, frozen=True, kw_only=True, tag_field="type", tag="take"):
    """Reserve the radio of this job, or keep it."""

    order: Number
    job_id: JobId


class Tune(Part, frozen=True, kw_only=True, tag_field="type", tag="tune"):
    """Tune it, and open it if it is closed."""

    order: Number
    job_id: JobId
    centre_hz: Hertz


class Give(Part, frozen=True, kw_only=True, tag_field="type", tag="give"):
    """The job does not need the radio any more."""

    job_id: JobId


class View(Part, frozen=True, kw_only=True, tag_field="type", tag="view"):
    """Send the spectrum of its radio like this."""

    job_id: JobId
    view: SpectrumView


class Took(Part, frozen=True, kw_only=True, tag_field="type", tag="took"):
    """This frame and those before it have arrived."""

    number: Numbered
    sequence: Numbered


class JobIs(Part, frozen=True, kw_only=True, tag_field="type", tag="job"):
    """How a job is now."""

    job: ScanJob


class Heard(Part, frozen=True, kw_only=True, tag_field="type", tag="heard"):
    """A signal has begun, goes on, or is over."""

    event: SignalEvent


ScanDown = Begin | Forget | Wish | RadioIs | Answer
ScanUp = Take | Tune | Give | View | Took | JobIs | Heard
SCAN_DOWN: Final[dict[str, type[ScanDown]]] = {
    "begin": Begin,
    "forget": Forget,
    "wish": Wish,
    "radio": RadioIs,
    "answer": Answer,
}
SCAN_UP: Final[dict[str, type[ScanUp]]] = {
    "take": Take,
    "tune": Tune,
    "give": Give,
    "view": View,
    "took": Took,
    "job": JobIs,
    "heard": Heard,
}
