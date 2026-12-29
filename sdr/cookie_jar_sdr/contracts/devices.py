"""Nodes and the radios on them (contract v1).

A **node** is a machine that has radios: the machine of the platform itself or a
remote one that dials in. A **device** is one physical radio on one node, however
many drivers can find it, because a lease must be on the thing and not on one of
its names. The schema names are those of the specification; the documents call a
device a radio.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from msgspec import Meta

from . import ids
from .base import PLAIN, Code, Contract, Label, Name, Part, Slug, UtcTime
from .capabilities import Transport

NodeId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.NODE))]
DeviceId = Annotated[str, Meta(pattern=ids.pattern(ids.IdKind.DEVICE))]


class NodeKind(StrEnum):
    """Where a node is."""

    LOCAL = "local"
    REMOTE = "remote"


class NodeState(StrEnum):
    """Whether a node may work and whether it is there."""

    #: It has asked to join; an administrator has not answered.
    PENDING = "pending"
    ONLINE = "online"
    OFFLINE = "offline"
    #: An administrator has shut it out. Its key no longer opens anything.
    REVOKED = "revoked"


class DeviceState(StrEnum):
    """What is known of a radio at the moment."""

    #: Found by a driver; an administrator has not added it.
    FOUND = "found"
    READY = "ready"
    #: A session runs on it.
    IN_USE = "in_use"
    #: It was there and is gone; the node keeps looking for it.
    LOST = "lost"
    #: It is there and does not work. ``error`` in the session says why.
    FAILED = "failed"
    #: An administrator has switched it off here.
    DISABLED = "disabled"


#: A radio is found again by these, so they have no other limit than their length.
_Word = Annotated[str, Meta(max_length=80, pattern=PLAIN)]


class FoundRadio(Part, frozen=True, kw_only=True):
    """A radio that is connected to a node, whatever number of drivers found it."""

    transport: Transport
    #: What kind of thing it is, such as the USB numbers ``0bda:2838``.
    product: _Word = ""
    serial: _Word = ""
    #: Where it is: the USB socket, the serial port, the network address.
    place: _Word
    drivers: Annotated[tuple[Slug, ...], Meta(min_length=1, max_length=8)]
    model: Label = ""
    chip: Label = ""
    firmware: Label = ""
    simulated: bool = False

    @property
    def identity(self) -> tuple[str, str, str]:
        """What stays when it is plugged in elsewhere."""
        return (self.transport.value, self.product, self.serial)

    @property
    def locator(self) -> str:
        """What names this radio on this node at this place."""
        return f"{self.transport.value}:{self.product}:{self.serial}@{self.place}"


class DriverReport(Part, frozen=True, kw_only=True):
    """A driver on a node, and whether it can work there."""

    name: Slug
    #: In words, such as "RTL-SDR stick by USB".
    title: Label = ""
    #: Why it does not work there. Absent if it does.
    problem: Code | None = None
    detail: Label = ""


class SDRNode(Contract, frozen=True, kw_only=True):
    """A machine with radios."""

    node_id: NodeId
    name: Name
    kind: NodeKind
    state: NodeState
    software: Label = ""
    machine: Label = ""
    created_at: UtcTime
    last_seen_at: UtcTime | None = None


class SDRDevice(Contract, frozen=True, kw_only=True):
    """A radio on a node."""

    device_id: DeviceId
    node_id: NodeId
    #: The driver that opens it, such as ``rtlsdr``. An administrator can change it.
    driver: Slug
    #: Every driver that has found this radio.
    drivers: Annotated[tuple[Slug, ...], Meta(max_length=8)] = ()
    name: Name
    state: DeviceState
    #: Whether its machine sees it. A radio that is switched off can be either.
    connected: bool
    #: The model as chosen by a person or read from the radio. All RTL-SDR sticks
    #: answer with the same USB numbers, so for them it is what the person chose.
    model: Label = ""
    #: The tuner chip or the ESP32 family, as read from the radio.
    chip: Label = ""
    #: Firmware of radios that have one.
    firmware: Label = ""
    #: What makes it this radio: the USB position, identifier and serial number, or
    #: the network address. Shown to administrators only and never logged.
    locator: Annotated[str, Meta(max_length=200, pattern=PLAIN)] = ""
    antenna: Label = ""
    simulated: bool = False
    created_at: UtcTime
    last_seen_at: UtcTime | None = None
