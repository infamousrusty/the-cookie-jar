"""Recordings: the bodies of requests and answers."""

from __future__ import annotations

from typing import Annotated, Final

from msgspec import Meta

from ..contracts import Part, ReceiveMode, Recording, RecordingKind
from ..contracts.activity import RecordingId
from ..contracts.base import Count, Dbfs, Hertz
from ..contracts.devices import DeviceId

#: The widest channel whose samples are recorded: one station of VHF radio.
WIDEST_HZ: Final = 200_000
#: The longest recording that somebody can ask for.
LONGEST_S: Final = 6 * 3600


class RecordingRequest(Part, frozen=True, kw_only=True):
    """Record a channel of an open radio. It needs no reservation and changes nothing at the
    radio. Sound has a mode, and the samples themselves have none."""

    device_id: DeviceId
    kind: RecordingKind = RecordingKind.AUDIO
    frequency_hz: Hertz
    bandwidth_hz: Annotated[int, Meta(ge=1, le=WIDEST_HZ)]
    mode: ReceiveMode | None = None
    #: For sound: silence is recorded while everything in the channel is weaker than this.
    squelch_dbfs: Dbfs | None = None
    #: It ends by itself after so many seconds.
    longest_s: Annotated[int, Meta(ge=1, le=LONGEST_S)] = 600

    def __post_init__(self) -> None:
        sound = self.kind is RecordingKind.AUDIO
        if sound != (self.mode is not None):
            raise ValueError("a mode is given exactly for sound")
        if not sound and self.squelch_dbfs is not None:
            raise ValueError("a squelch is for sound only")


class RecordingQuery(Part, frozen=True, kw_only=True):
    """Which recordings to read, the newest first."""

    before: RecordingId | None = None
    device_id: DeviceId | None = None
    #: Only this one.
    recording_id: RecordingId | None = None
    #: Also those whose file is deleted.
    deleted: bool = False
    limit: Annotated[int, Meta(ge=1, le=500)] = 100


class RecordingPage(Part, frozen=True, kw_only=True):
    """Recordings, the newest first, and the room that there is for all of them."""

    recordings: tuple[Recording, ...]
    #: Give this as ``before`` to read on. Absent at the end.
    next: RecordingId | None = None
    used_bytes: Count
    limit_bytes: Count
