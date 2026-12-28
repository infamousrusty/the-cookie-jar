"""The messages between a page and the platform on ``/stream``.

A page sends :class:`Watch`, :class:`Listen`, :class:`Unwatch` and :class:`Drawn`. It gets
everything about the radios, the scans, the signals, the decoders and the recordings without
asking, spectra of what it watches and the sound of what it listens to as binary frames, and the
rest of the messages here. Every message is a JSON object with its kind in ``type``.
"""

from __future__ import annotations

from typing import Annotated, Final

from msgspec import Meta

from ..contracts import (
    DecoderInstance,
    DecoderResult,
    DeviceStatus,
    Part,
    ReceiverLease,
    Recording,
    ScanJob,
    SignalEvent,
    SpectrumView,
)
from ..contracts.activity import DecoderId
from ..contracts.base import Code
from ..contracts.devices import DeviceId
from ..contracts.streaming import AudioChannel, Peaks
from .radios import Radio

#: Chosen by the page. Each frame carries it.
Subscription = Annotated[int, Meta(ge=0, le=65_535)]
Sequence = Annotated[int, Meta(ge=0, le=2**32 - 1)]
#: So many signals does one message hold at most.
MOST_SIGNALS: Final = 200
#: And so many results of decoders.
MOST_RESULTS: Final = 200


# --- from the page ---


class Watch(Part, frozen=True, kw_only=True, tag_field="type", tag="watch"):
    """Show me the spectrum of this radio, whenever it is open. With a number that is in
    use already, this takes the place of what it stood for. Frames of the view before can
    still be on their way with that number, so a new number for each view is better."""

    subscription: Subscription
    device_id: DeviceId
    view: SpectrumView = SpectrumView()


class Listen(Part, frozen=True, kw_only=True, tag_field="type", tag="listen"):
    """Let me hear this channel, whenever the radio is open and receives it. It needs the
    role operator, and changes nothing at the radio. With the number of a channel that is
    listened to already, this one takes its place, and the sound goes on."""

    subscription: Subscription
    device_id: DeviceId
    channel: AudioChannel


class Unwatch(Part, frozen=True, kw_only=True, tag_field="type", tag="unwatch"):
    """I do not want to see or hear it any more."""

    subscription: Subscription


class Drawn(Part, frozen=True, kw_only=True, tag_field="type", tag="drawn"):
    """This frame is on the screen or on its way to the loudspeaker, and those before it are
    done with. A page that does not say so gets no more frames after half a second of them,
    or after two."""

    subscription: Subscription
    sequence: Sequence


# --- to the page ---


class RadioNow(Part, frozen=True, kw_only=True, tag_field="type", tag="radio"):
    """Everything about a radio: at first, and whenever more has changed than what is in
    :class:`RadioStatus`, such as its name or the state of its session."""

    radio: Radio


class RadioStatus(Part, frozen=True, kw_only=True, tag_field="type", tag="status"):
    """How a radio is now. Sent at every change, and every other second."""

    status: DeviceStatus
    lease: ReceiverLease | None = None


class RadioRemoved(Part, frozen=True, kw_only=True, tag_field="type", tag="removed"):
    """The platform has forgotten this radio."""

    device_id: DeviceId


class ScanNow(Part, frozen=True, kw_only=True, tag_field="type", tag="scan"):
    """How a scan is: at first of each one that has not ended, and whenever it has changed.
    Its states follow each other faster than this is sent. After its end nothing more comes."""

    job: ScanJob


class SignalsHeard(Part, frozen=True, kw_only=True, tag_field="type", tag="signals"):
    """Signals that have begun, that go on, or that are over. The same one comes again with
    the same id."""

    events: Annotated[tuple[SignalEvent, ...], Meta(max_length=MOST_SIGNALS)]
    #: Others were left out. All of them can be read under ``/events``.
    missed: bool = False


class DecoderNow(Part, frozen=True, kw_only=True, tag_field="type", tag="decoder"):
    """How a decoder is: at first of each one, whenever its state changes, and every other
    second if only its counts have changed."""

    decoder: DecoderInstance


class DecoderRemoved(Part, frozen=True, kw_only=True, tag_field="type", tag="decoder_removed"):
    """This decoder is not there any more."""

    decoder_id: DecoderId


class ResultsHeard(Part, frozen=True, kw_only=True, tag_field="type", tag="results"):
    """What the decoders have understood. Not all of it is stored."""

    results: Annotated[tuple[DecoderResult, ...], Meta(max_length=MOST_RESULTS)]
    #: Others were left out.
    missed: bool = False


class RecordingNow(Part, frozen=True, kw_only=True, tag_field="type", tag="recording"):
    """How a recording is: at first of each one that is being made, whenever its state changes,
    also when it is deleted, and every other second while its file grows."""

    recording: Recording


class AllTold(Part, frozen=True, kw_only=True, tag_field="type", tag="all_told"):
    """Every radio and every decoder that there is, and every scan and every recording that has
    not ended, has been told of on this connection. What else a page remembers from before a
    break is gone. Sent at first, and every other second, so a page that hears nothing for longer
    is cut off."""


class StrongestSignals(Part, frozen=True, kw_only=True, tag_field="type", tag="peaks"):
    """The strongest signals of what is watched, once a second if the view asks for them."""

    subscription: Subscription
    found: Peaks


class Silent(Part, frozen=True, kw_only=True, tag_field="type", tag="silent"):
    """Why there is no sound of what is listened to, although the radio is open: it is tuned
    to another place, or it is too slow for this channel. Without a code there is sound
    again. The first of these messages comes before any sound does."""

    subscription: Subscription
    code: Code | None = None
    detail: str = ""


class WatchRefused(Part, frozen=True, kw_only=True, tag_field="type", tag="refused"):
    """This cannot be watched or listened to, or not any more."""

    subscription: Subscription
    code: Code
    detail: str = ""


class Ended(Part, frozen=True, kw_only=True, tag_field="type", tag="ended"):
    """The last message, with the reason. The connection is closed after it."""

    code: Code
    detail: str = ""


FromPage = Watch | Listen | Unwatch | Drawn
ToPage = (
    RadioNow
    | RadioStatus
    | RadioRemoved
    | ScanNow
    | SignalsHeard
    | DecoderNow
    | DecoderRemoved
    | ResultsHeard
    | RecordingNow
    | AllTold
    | StrongestSignals
    | Silent
    | WatchRefused
    | Ended
)
FROM_PAGE: Final[dict[str, type[FromPage]]] = {
    "watch": Watch,
    "listen": Listen,
    "unwatch": Unwatch,
    "drawn": Drawn,
}
TO_PAGE: Final[dict[str, type[ToPage]]] = {
    "radio": RadioNow,
    "status": RadioStatus,
    "removed": RadioRemoved,
    "scan": ScanNow,
    "signals": SignalsHeard,
    "decoder": DecoderNow,
    "decoder_removed": DecoderRemoved,
    "results": ResultsHeard,
    "recording": RecordingNow,
    "all_told": AllTold,
    "peaks": StrongestSignals,
    "silent": Silent,
    "refused": WatchRefused,
    "ended": Ended,
}
