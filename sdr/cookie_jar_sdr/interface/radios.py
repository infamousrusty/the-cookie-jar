"""Requests and answers about nodes, radios, leases and sessions."""

from __future__ import annotations

from typing import Annotated

import msgspec
from msgspec import Meta

from ..contracts import (
    ContractError,
    Delivery,
    DeviceCapabilities,
    DeviceStatus,
    Part,
    ReceiverConfiguration,
    ReceiverLease,
    ReceiverSession,
    SDRDevice,
    SDRNode,
)
from ..contracts.base import (
    PLAIN,
    Code,
    Hertz,
    Label,
    Name,
    Private,
    SampleRate,
    Slug,
    UtcTime,
    whole,
)
from ..contracts.capabilities import Gain
from ..contracts.devices import DeviceId, NodeId
from ..contracts.sessions import LeaseId, Revision, Run, SessionId

Ppm = Annotated[float, Meta(ge=-1000, le=1000)]
Points = Annotated[int, Meta(ge=16, le=65_536)]
#: Where a node reaches the platform. HTTPS only, and nothing after the port.
ServerUrl = Annotated[
    str,
    Meta(
        pattern=whole(r"https://([A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(:[0-9]{1,5})?"), max_length=200
    ),
]


# --- nodes ---


class NodeList(Part, frozen=True, kw_only=True):
    """All nodes, those that ask to join included."""

    nodes: tuple[SDRNode, ...]


class NodeChange(Part, frozen=True, kw_only=True):
    """What to change of a node. What is absent stays."""

    name: Name | None = None
    #: ``true`` lets a node in that asks to join. ``false`` shuts a node out for
    #: good: its key opens nothing any more, and it has to join again.
    admitted: bool | None = None


class EnrolmentRequest(Part, frozen=True, kw_only=True):
    """A new machine that shall join."""

    name: Name
    url: ServerUrl


class Enrolment(Private, frozen=True, kw_only=True):
    """The text that is given to the new machine, once, on a safe way."""

    text: str
    expires_at: UtcTime


class JoinRequest(Private, frozen=True, kw_only=True):
    """What the new machine sends."""

    code: Annotated[str, Meta(max_length=80, pattern=PLAIN)]
    software: Label = ""
    machine: Label = ""


class Joined(Private, frozen=True, kw_only=True):
    """The key of the new node. It opens something once an administrator says so."""

    node_id: NodeId
    key: str


class DriverOnNode(Part, frozen=True, kw_only=True):
    """Whether a driver works on one machine."""

    node_id: NodeId
    #: Why it does not. Absent if it does.
    problem: Code | None = None
    #: For administrators only.
    detail: Label = ""


class InstalledDriver(Part, frozen=True, kw_only=True):
    """What opens one kind of radio."""

    name: Slug
    title: Label = ""
    nodes: tuple[DriverOnNode, ...]


class DriverList(Part, frozen=True, kw_only=True):
    """The drivers of the machines that are connected now."""

    drivers: tuple[InstalledDriver, ...]


# --- radios ---


class Radio(Part, frozen=True, kw_only=True):
    """One radio with everything that is known about it now."""

    device: SDRDevice
    #: Absent until the radio was opened for the first time.
    capabilities: DeviceCapabilities | None = None
    status: DeviceStatus
    lease: ReceiverLease | None = None
    session: ReceiverSession | None = None


class RadioList(Part, frozen=True, kw_only=True):
    """All radios."""

    radios: tuple[Radio, ...]


class DeviceChange(Part, frozen=True, kw_only=True):
    """What to change of a radio. What is absent stays."""

    name: Name | None = None
    #: ``true`` puts a radio into service that was found or switched off.
    enabled: bool | None = None
    #: One of the drivers that found it.
    driver: Slug | None = None
    model: Label | None = None
    antenna: Label | None = None


class LeaseRequest(Part, frozen=True, kw_only=True):
    """A wish to use a radio."""

    #: Go on with this reservation, and make no new one if it has ended.
    renew: LeaseId | None = None
    #: Take it from another person, which only an administrator can do, or from another
    #: page of one's own.
    take_over: bool = False

    def __post_init__(self) -> None:
        if self.renew is not None and self.take_over:
            raise ValueError("a reservation is renewed or taken over, and not both")


class SessionRequest(Part, frozen=True, kw_only=True):
    """The settings to open a radio with."""

    centre_hz: Hertz
    sample_rate_sps: SampleRate
    delivery: Delivery = Delivery.STREAM
    spectrum_size: Points | None = None
    automatic_gain: bool = False
    gain: Gain | None = None
    correction_ppm: Ppm = 0.0

    def as_configuration(self, device_id: str) -> ReceiverConfiguration:
        """The same as a record. The radio gives it its numbers."""
        try:
            return ReceiverConfiguration(
                device_id=device_id, run=0, revision=0, **msgspec.structs.asdict(self)
            )
        except ValueError as exc:
            raise ContractError("bad_record", str(exc)) from None


class ConfigurationChange(Part, frozen=True, kw_only=True):
    """What to change of the settings. What is absent stays.

    ``run`` and ``revision`` are those that the client has seen. If the settings are
    others by now, the change is refused.
    """

    run: Run
    revision: Revision
    centre_hz: Hertz | None = None
    sample_rate_sps: SampleRate | None = None
    delivery: Delivery | None = None
    spectrum_size: Points | None = None
    automatic_gain: bool | None = None
    gain: Gain | None = None
    correction_ppm: Ppm | None = None

    def applied_to(self, present: ReceiverConfiguration) -> ReceiverConfiguration:
        """The settings after the change."""
        if (self.run, self.revision) != (present.run, present.revision):
            raise ContractError("changed_meanwhile")
        wanted = {
            name: value
            for name, value in msgspec.structs.asdict(self).items()
            if value is not None and name not in ("run", "revision")
        }
        # A gain means that it is not automatic, and the other way round. A delivery
        # of samples has no spectrum size.
        if "gain" in wanted:
            wanted.setdefault("automatic_gain", False)
        elif wanted.get("automatic_gain"):
            wanted["gain"] = None
        if wanted.get("delivery") not in (None, Delivery.SPECTRUM):
            wanted.setdefault("spectrum_size", None)
        try:
            return msgspec.structs.replace(present, **wanted)
        except ValueError as exc:
            raise ContractError("bad_record", str(exc)) from None


class SessionQuery(Part, frozen=True, kw_only=True):
    """Which sessions to read, newest first."""

    before: SessionId | None = None
    device_id: DeviceId | None = None
    limit: Annotated[int, Meta(ge=1, le=500)] = 100


class SessionPage(Part, frozen=True, kw_only=True):
    """Sessions, newest first."""

    sessions: tuple[ReceiverSession, ...]
    #: Give this as ``before`` to read on. Absent at the end.
    next: SessionId | None = None
