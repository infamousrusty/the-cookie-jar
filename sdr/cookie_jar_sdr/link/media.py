"""Spectra and sound on their way from ``dsp`` to the controller, and from there to a page.

They go over a connection of their own, so that they are never in the way of an order.
Nobody waits for a slow reader. A reader confirms what it has taken in, and a few frames may
be on their way without that. Of the other spectra only the newest one is kept, and of the
sound a short piece.

What a decoder has understood comes the same way. Its samples never leave the machine. The
only samples that do are those of one narrow channel that somebody records.

**Down** go :class:`Watch`, :class:`Listen`, :class:`Record`, :class:`Decode`,
:class:`Unwatch` and :class:`Took`. **Up** go binary frames, whose subscription is the number
of the watch, :class:`Strongest`, :class:`Silent`, :class:`WorkerIs` and :class:`Understood`.
"""

from __future__ import annotations

from collections import deque
from typing import Annotated, Final

import msgspec
from aiohttp import ClientWebSocketResponse, web
from msgspec import Meta

from ..contracts import Part
from ..contracts.base import Code
from ..contracts.devices import DeviceId
from ..contracts.streaming import AudioChannel, Peaks, SpectrumView
from .decoders import DecoderChannel, DecoderWork, Understood, WorkerIs
from .wire import Numbered, Took, Wire

#: Where this connection is made: at the socket for nodes, and below the api.
MEDIA_PATH: Final = "/node/media"
#: Frames of sound in a second, about.
SOUNDS_PER_S: Final = 17
#: Of so many of them the oldest is thrown away for the next one: that is half a second on
#: the way from a node, and a whole one on the way to a page.
KEPT_AT_A_NODE: Final = 8
KEPT_FOR_A_PAGE: Final = 16
#: A recording can be late, and shall be whole. That is four seconds.
KEPT_FOR_A_RECORDING: Final = 68


class Watch(Part, frozen=True, kw_only=True, tag_field="type", tag="watch"):
    """Send spectra of this radio, whenever it is open. The same number again changes the
    view."""

    number: Numbered
    device_id: DeviceId
    view: SpectrumView


class Listen(Part, frozen=True, kw_only=True, tag_field="type", tag="listen"):
    """Send the sound of this channel, whenever the radio is open and hears it. The same
    number again changes the channel, if possible without a break."""

    number: Numbered
    device_id: DeviceId
    channel: AudioChannel


class Record(Part, frozen=True, kw_only=True, tag_field="type", tag="record"):
    """Send this channel for a recording, its sound or its samples, whenever the radio is open
    and hears it. Samples come in the frames that a decoder gets."""

    number: Numbered
    device_id: DeviceId
    sound: AudioChannel | None = None
    samples: DecoderChannel | None = None

    def __post_init__(self) -> None:
        if (self.sound is None) == (self.samples is None):
            raise ValueError("a recording is either of sound or of samples")

    @property
    def wanted(self) -> AudioChannel | DecoderChannel:
        """What it is of."""
        found = self.sound or self.samples
        if found is None:
            raise ValueError("a recording is of something")
        return found


class Unwatch(Part, frozen=True, kw_only=True, tag_field="type", tag="unwatch"):
    """Send no more of this, whatever it was."""

    number: Numbered


class Decode(Part, frozen=True, kw_only=True, tag_field="type", tag="decode"):
    """Let the decoder of this kind work on this channel, whenever the radio is open and hears
    it, and send what it understands."""

    number: Numbered
    device_id: DeviceId
    work: DecoderWork


class Strongest(Part, frozen=True, kw_only=True, tag_field="type", tag="peaks"):
    """The strongest signals in one of the newest frames."""

    number: Numbered
    found: Peaks


class Silent(Part, frozen=True, kw_only=True, tag_field="type", tag="silent"):
    """Why there is nothing of this channel although the radio is open, or with no code
    that there is something again."""

    number: Numbered
    code: Code | None = None
    detail: Annotated[str, Meta(max_length=80)] = ""


MediaDown = Watch | Listen | Record | Decode | Unwatch | Took
MediaUp = Strongest | Silent | WorkerIs | Understood
MEDIA_DOWN: Final[dict[str, type[MediaDown]]] = {
    "watch": Watch,
    "listen": Listen,
    "record": Record,
    "decode": Decode,
    "unwatch": Unwatch,
    "took": Took,
}
MEDIA_UP: Final[dict[str, type[MediaUp]]] = {
    "peaks": Strongest,
    "silent": Silent,
    "worker": WorkerIs,
    "understood": Understood,
}


class _Row:
    """The frames of one subscription."""

    def __init__(self, frames_per_s: int, keep: int) -> None:
        #: Half a second may be on its way, and two frames at least, so that a long line
        #: is no slow one.
        self.most = max(2, frames_per_s // 2)
        self.waiting: deque[tuple[int, bytes]] = deque(maxlen=keep)
        self.on_the_way: deque[int] = deque()


class Outbox:
    """Frames that wait for a reader: of each subscription only the newest."""

    def __init__(self) -> None:
        self._rows: dict[int, _Row] = {}

    def open(self, number: int, frames_per_s: int, keep: int = 1) -> None:
        """Begin a subscription, of which so many frames may wait."""
        self._rows[number] = _Row(frames_per_s, keep)

    def close(self, number: int) -> None:
        self._rows.pop(number, None)

    def put(self, number: int, sequence: int, frame: bytes) -> bool:
        """Keep this one. Gives whether another one was thrown away for it."""
        row = self._rows.get(number)
        if row is None:
            return False
        skipped = len(row.waiting) == row.waiting.maxlen
        row.waiting.append((sequence, frame))
        return skipped

    def took(self, number: int, sequence: int) -> None:
        """The reader has this one, and with it every one before."""
        row = self._rows.get(number)
        if row is not None and sequence in row.on_the_way:
            while row.on_the_way.popleft() != sequence:
                pass

    def take(self) -> bytes | None:
        """What can go now. Every subscription has its turn."""
        for number, row in self._rows.items():
            if row.waiting and len(row.on_the_way) < row.most:
                sequence, frame = row.waiting.popleft()
                row.on_the_way.append(sequence)
                self._rows[number] = self._rows.pop(number)
                return frame
        return None


class FrameWire[M: msgspec.Struct](Wire[M]):
    """A connection on which messages go first, and frames as fast as they are read."""

    def __init__(
        self,
        socket: web.WebSocketResponse | ClientWebSocketResponse,
        incoming: dict[str, type[M]],
        name: str,
        *,
        strict: bool = False,
    ) -> None:
        super().__init__(socket, incoming, name, strict=strict)
        self.outbox: Final = Outbox()

    def show(self, number: int, sequence: int, frame: bytes) -> bool:
        """Send this frame as soon as the reader is ready for it. Gives whether an older
        one is left out for it."""
        skipped = self.outbox.put(number, sequence, frame)
        self._news.set()
        return skipped

    def took(self, number: int, sequence: int) -> None:
        self.outbox.took(number, sequence)
        self._news.set()

    def _next_frame(self) -> bytes | None:
        return self.outbox.take()
