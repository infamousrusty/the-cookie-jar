"""A radio at work: its settings, its session and who holds it (contract v1)."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from msgspec import Meta

from . import ids
from .base import Code, Contract, Count, Dbfs, Hertz, Name, SampleRate, Share, UtcTime, whole
from .capabilities import Delivery, Gain
from .devices import DeviceId, DeviceState

SessionId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.SESSION))]
LeaseId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.LEASE))]
#: Counts the settings that the node has put into force since the radio was opened.
Revision = Annotated[int, Meta(ge=0, le=2**32 - 1)]
#: Another number each time a radio is opened, so that revisions of two openings
#: cannot be mixed up.
Run = Annotated[int, Meta(ge=0, le=2**32 - 1)]


class ReceiverConfiguration(Contract, frozen=True, kw_only=True):
    """The settings of a radio.

    The node, not the client, gives a change its revision, and only once nothing
    heard before the change is left. Every block of samples and every spectrum
    carries the revision that was in force for all of it. That is how the scanner
    knows that what it measures was heard after its own tuning command.
    """

    device_id: DeviceId
    #: The two together name one setting. In a request they are those that the
    #: client has seen, so that nobody undoes a change without noticing, also not
    #: after the radio was opened again.
    run: Run
    revision: Revision
    centre_hz: Hertz
    sample_rate_sps: SampleRate
    delivery: Delivery = Delivery.STREAM
    automatic_gain: bool = False
    #: One of the values of the radio's gain range, in that range's unit.
    gain: Gain | None = None
    correction_ppm: Annotated[float, Meta(ge=-1000, le=1000)] = 0.0
    #: Points of the spectrum that the radio computes itself. Spectra that the
    #: platform computes from samples are no setting of the radio: each watcher
    #: chooses their own.
    spectrum_size: Annotated[int, Meta(ge=16, le=65_536)] | None = None

    def __post_init__(self) -> None:
        if (self.delivery is Delivery.SPECTRUM) != (self.spectrum_size is not None):
            raise ValueError("a spectrum size is given exactly when the radio delivers spectra")
        if self.automatic_gain and self.gain is not None:
            raise ValueError("gain is either automatic or a value")


class SessionState(StrEnum):
    """The life of a session."""

    OPENING = "opening"
    RUNNING = "running"
    #: The radio went away; the node tries to open it again.
    RECOVERING = "recovering"
    CLOSED = "closed"
    FAILED = "failed"

    @property
    def ended(self) -> bool:
        """Whether nothing follows."""
        return self in (SessionState.CLOSED, SessionState.FAILED)


class ReceiverSession(Contract, frozen=True, kw_only=True):
    """One period of work of one radio, from open to close."""

    session_id: SessionId
    device_id: DeviceId
    state: SessionState
    #: The last one in force. Its ``run`` changes when a lost radio comes back.
    configuration: ReceiverConfiguration
    started_at: UtcTime
    ended_at: UtcTime | None = None
    error: Code | None = None
    samples: Count = 0
    #: Samples that this platform threw away because something was slow. Exact, unless
    #: a library says only that it lost some.
    dropped_samples: Count = 0
    #: Samples that should have come by the clock and did not. An estimate, because
    #: an RTL-SDR does not report a loss.
    missing_samples: Count = 0
    reconnects: Count = 0

    def __post_init__(self) -> None:
        if self.configuration.device_id != self.device_id:
            raise ValueError("the configuration is that of another radio")
        if self.state.ended != (self.ended_at is not None):
            raise ValueError("a session has an end exactly when it has ended")
        if self.ended_at is not None and self.ended_at < self.started_at:
            raise ValueError("a session ends before it begins")


class LeasePurpose(StrEnum):
    """Why a radio is held. The order is the order of rights: see ``PRIORITY``."""

    MANUAL = "manual"
    DECODER = "decoder"
    SCAN = "scan"


#: Who may take a radio from whom: a higher number takes it from a lower one. A
#: person always comes before a machine.
PRIORITY: dict[LeasePurpose, int] = {
    LeasePurpose.MANUAL: 30,
    LeasePurpose.DECODER: 20,
    LeasePurpose.SCAN: 10,
}


#: Who can hold a radio for which purpose. Without this a machine could hold one
#: with the rights of a person.
HOLDERS: dict[LeasePurpose, str] = {
    LeasePurpose.MANUAL: ids.IdKind.USER.value,
    LeasePurpose.DECODER: ids.IdKind.DECODER.value,
    LeasePurpose.SCAN: ids.IdKind.JOB.value,
}


class ReceiverLease(Contract, frozen=True, kw_only=True):
    """The right to control one radio, for a short time and renewed.

    ``term`` rises with every start of the controller, ``fence`` with every lease
    of a device. A command carries both, and the agent compares them at the moment
    it applies the command. One that was on its way when the lease changed hands
    does nothing. The times are for people: a lease runs out by a clock that does
    not jump.
    """

    lease_id: LeaseId
    device_id: DeviceId
    purpose: LeasePurpose
    #: The user, job or decoder that holds it.
    holder_id: Annotated[str, Meta(pattern=whole(rf"(u_|j_|dc_){ids.BODY}"))]
    holder_name: Name
    term: Annotated[int, Meta(ge=1, le=2**53 - 1)]
    fence: Annotated[int, Meta(ge=1, le=2**53 - 1)]
    acquired_at: UtcTime
    expires_at: UtcTime

    def __post_init__(self) -> None:
        if self.expires_at <= self.acquired_at:
            raise ValueError("a lease must end after it begins")
        if not self.holder_id.startswith(HOLDERS[self.purpose]):
            raise ValueError("this holder cannot have a lease for this purpose")


class DeviceStatus(Contract, frozen=True, kw_only=True):
    """How a radio is at this moment: the status message of a stream.

    It is sent when something changes and at least every few seconds, so a console
    that hears nothing knows that the connection is gone and not that all is well.
    """

    device_id: DeviceId
    at: UtcTime
    state: DeviceState
    session_id: SessionId | None = None
    #: The configuration that the radio has confirmed.
    configuration: ReceiverConfiguration | None = None
    #: ``None`` where the radio does not report it.
    locked: bool | None = None
    level_dbfs: Dbfs | None = None
    overload: bool = False
    #: As in the session, since it began.
    dropped_samples: Count = 0
    missing_samples: Count = 0
    #: Spectra that were left out because the way from the node was too slow. What a page
    #: itself is too slow for it sees by the numbers of its frames.
    skipped_frames: Count = 0
    #: Share of one processor core that the signal processing takes.
    load: Share | None = None
    error: Code | None = None

    def __post_init__(self) -> None:
        if self.configuration is not None and self.configuration.device_id != self.device_id:
            raise ValueError("the configuration is that of another radio")
