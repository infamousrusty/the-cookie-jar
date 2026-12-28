"""What the platform tells a broker for MQTT, for programs that do something when a sensor
sends, a signal appears or a radio is gone.

Each class here is a topic below the prefix that the administrator has chosen, and what is
not in it does not leave the platform this way: no content, nobody's name, no position, and
nothing that names a transmitter as it was sent. Nothing comes back from the broker.
"""

from __future__ import annotations

from typing import Annotated, Final

import msgspec
from msgspec import Meta

from ..contracts import Contract, DeviceState, Part, RecordingKind, RecordingState, ScanState
from ..contracts.activity import DecoderId, EventId, FieldName, FieldValue, RecordingId
from ..contracts.base import (
    PLAIN,
    Code,
    Count,
    Dbfs,
    Hertz,
    Label,
    Name,
    Seconds,
    Slug,
    UtcTime,
    Width,
)
from ..contracts.devices import DeviceId, NodeId
from ..contracts.scanning import JobId


class NodeIs(Part, frozen=True, kw_only=True):
    """A machine with radios."""

    node_id: NodeId
    name: Name
    connected: bool


class RadioIs(Part, frozen=True, kw_only=True):
    """A radio. The strength of what it receives is with the numbers for Prometheus."""

    device_id: DeviceId
    name: Name
    node_id: NodeId
    state: DeviceState
    #: While it is open. A scan goes from place to place too fast to be followed here.
    centre_hz: Hertz | None = None
    error: Code | None = None


class PlatformIs(Contract, frozen=True, kw_only=True, tag_field="type", tag="state"):
    """Everything as it is now, told at every change. The broker keeps the last one."""

    version: Label
    nodes: Annotated[tuple[NodeIs, ...], Meta(max_length=1000)]
    radios: Annotated[tuple[RadioIs, ...], Meta(max_length=1000)]
    #: How many have not ended.
    scans: Count
    recordings: Count


class SignalIs(Contract, frozen=True, kw_only=True, tag_field="type", tag="signals"):
    """A signal, when it begins and once more when it has ended."""

    event_id: EventId
    device_id: DeviceId
    radio: Name
    job_id: JobId | None = None
    started_at: UtcTime
    ended_at: UtcTime | None = None
    heard_s: Seconds
    frequency_hz: Hertz
    bandwidth_hz: Width
    peak_dbfs: Dbfs
    noise_dbfs: Dbfs
    recording_id: RecordingId | None = None
    simulated: bool = False


class ScanIs(Contract, frozen=True, kw_only=True, tag_field="type", tag="scans"):
    """A scan, whenever its state changes."""

    job_id: JobId
    name: Name
    device_id: DeviceId
    radio: Name
    state: ScanState
    reason: Code | None = None
    signals: Count
    changed_at: UtcTime


class RecordingIs(Contract, frozen=True, kw_only=True, tag_field="type", tag="recordings"):
    """A recording, whenever its state changes. Whoever may hear it fetches it from the
    platform."""

    recording_id: RecordingId
    device_id: DeviceId
    radio: Name
    kind: RecordingKind
    state: RecordingState
    reason: Code | None = None
    frequency_hz: Hertz
    started_at: UtcTime
    length_s: Seconds
    size_bytes: Count


class ReadingIs(Contract, frozen=True, kw_only=True, tag_field="type", tag="readings"):
    """What a sensor has measured, or how a transmission was sent."""

    decoder_id: DecoderId
    decoder: Name
    #: The kind of the decoder, and of what it has heard.
    kind: Slug
    subject_kind: Slug
    #: Always the same for the same sensor, and made from its number in a way that nobody
    #: outside can repeat.
    subject: Annotated[str, Meta(max_length=80, pattern=PLAIN)] = ""
    device_id: DeviceId
    radio: Name
    heard_at: UtcTime
    frequency_hz: Hertz | None = None
    fields: Annotated[dict[FieldName, FieldValue], Meta(max_length=64)] = msgspec.field(
        default_factory=dict
    )
    simulated: bool = False


Fact = PlatformIs | SignalIs | ScanIs | RecordingIs | ReadingIs

#: The facts by the last word of their topic.
FACTS: Final[dict[str, type[Fact]]] = {
    "state": PlatformIs,
    "signals": SignalIs,
    "scans": ScanIs,
    "recordings": RecordingIs,
    "readings": ReadingIs,
}
#: Whether the platform is there. It is the only topic that holds a single word.
STATUS_TOPIC: Final = "status"
ONLINE: Final = "online"
OFFLINE: Final = "offline"
