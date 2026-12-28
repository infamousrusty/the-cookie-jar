"""Spectra and sound from the nodes, passed on to whoever wants to see or hear them, what the
decoders there have understood, and what is recorded.

Those who want the same view of the same radio share one feed, so that a remote node
sends it once. The same goes for those who listen to the same channel. A slow reader misses
frames, and nobody else notices.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Final, NamedTuple

import msgspec
from aiohttp import web

from ..contracts import AudioFrame, ContractError, SpectrumFrame, SpectrumView, decode_frame
from ..contracts.frames import Frame, numbered
from ..contracts.streaming import AudioChannel, Peaks
from ..link import media
from ..link.decoders import (
    DecoderChannel,
    DecoderWork,
    Piece,
    Understood,
    WorkerIs,
    is_piece,
    read_piece,
)
from ..link.wire import Throttle, Took
from ..store.nodes import Admission
from .registry import Registry

log = logging.getLogger(__name__)

#: Different views of one radio, for everybody together and for one person. Each of them
#: is work for its node.
MOST_VIEWS: Final = 16
MOST_OF_ONE_RADIO: Final = 8
MOST_FEEDS: Final = 128
#: Channels of one radio that are listened to, for everybody together and for one person.
MOST_CHANNELS: Final = 16
MOST_CHANNELS_OF_ONE: Final = 4
#: Points in a second that one person gets from one radio. The largest view that there is
#: has a few less.
MOST_POINTS: Final = 4_000_000

#: Pieces of 4 KiB in a second from a node, besides the frames that it was asked for. Of
#: those it may send so many times as many as were wanted, and a few more, so that it can
#: make up for a break.
_FROM_A_NODE: Final = 8_192
_PIECE: Final = 4096
_IN_A_HURRY: Final = 2
_A_FEW: Final = 10
_MOST_COUNTED: Final = 2**53 - 1

#: What a node says about the work of a decoder, and nothing once nobody knows.
HeardOfWork = media.Silent | WorkerIs | Understood | None
#: And what it says about a recording.
HeardForTape = media.Silent | AudioFrame | Piece | None


class Viewer[M: msgspec.Struct](media.FrameWire[M]):
    """A connection that frames are sent to: a page, or the scanner."""

    #: What it watches, by the number that it has chosen.
    watches: dict[int, Feed]

    def on_behalf_of(self, number: int) -> str:
        """The person or the scan whose limits count."""
        raise NotImplementedError

    def found(self, number: int, peaks: Peaks) -> None:
        """These are the strongest signals."""

    def silent(self, number: int, code: str | None, detail: str) -> None:
        """Why there is no sound, or without a code that there is some again."""

    def gone(self, number: int) -> None:
        """The radio of this view is not there any more."""


class MediaLink(media.FrameWire[media.MediaUp]):
    """The connection on which a node sends spectra and sound."""

    def __init__(
        self,
        node_id: str,
        socket: web.WebSocketResponse,
        heard: Callable[[MediaLink, bytes], None],
        clock: Callable[[], float],
    ) -> None:
        super().__init__(socket, media.MEDIA_UP, f"the node {node_id}")
        self.node_id = node_id
        #: What was asked for, by its number, and whether that has left for certain.
        self._asked: dict[int, bool] = {}
        self._heard = heard
        self._throttle = Throttle(_FROM_A_NODE, clock)

    async def _came(self, length: int) -> None:
        await self._throttle.wait()
        self._throttle.add(1 + length // _PIECE)

    def _frame_came(self, raw: bytes) -> None:
        self._heard(self, raw)

    def was_wanted(self, raw: bytes) -> None:
        """This frame is one that we have asked for, so it does not count."""
        self._throttle.add(-1 - len(raw) // _PIECE)

    def ask(self, feed: Feed | Errand) -> None:
        """Ask for this."""
        self._asked[feed.number] = self._has_left(feed.number)
        self.note(("view", feed.number), feed.message)

    def _has_left(self, number: int) -> bool:
        """Whether the node was told of this number. What waits is taken back."""
        waits = self.take_back(("view", number))
        return number in self._asked and (self._asked[number] or not waits)

    def forget(self, feed: Feed | Errand) -> None:
        """Nobody wants this any more. If the node has not heard of it yet, it need not
        hear of it at all."""
        number = feed.number
        self.take_back(("took", number))
        if self._has_left(number):
            self.note(("view", number), media.Unwatch(number=number))
        self._asked.pop(number, None)


class _Pace:
    """How many frames have come in about a second."""

    def __init__(self, frames_per_s: int) -> None:
        self._most = _IN_A_HURRY * frames_per_s + _A_FEW
        self._since = 0.0
        self._came = 0

    def is_too_fast(self, moment: float) -> bool:
        """Count a frame. Says whether there are many more than were wanted."""
        if not 0 <= moment - self._since < 1:
            self._since, self._came = moment, 0
        self._came += 1
        return self._came > self._most


class Feed:
    """One view or one channel of one radio, for all who want exactly that."""

    def __init__(self, number: int, device_id: str, wanted: SpectrumView | AudioChannel) -> None:
        self.number = number
        self.device_id = device_id
        self.wanted = wanted
        #: What the node said last about why there is no sound.
        self.silent: media.Silent | None = None
        #: Who gets it under which number, and the sequence of their last frame.
        self.followers: dict[tuple[Viewer, int], int] = {}
        #: The sequence of the last frame from the node.
        self.last: int | None = None
        self.pace = _Pace(self.frames_per_s)

    @property
    def message(self) -> media.MediaDown:
        """What the node is told."""
        number, device_id, wanted = self.number, self.device_id, self.wanted
        if isinstance(wanted, AudioChannel):
            return media.Listen(number=number, device_id=device_id, channel=wanted)
        return media.Watch(number=number, device_id=device_id, view=wanted)

    @property
    def is_sound(self) -> bool:
        return isinstance(self.wanted, AudioChannel)

    @property
    def frames_per_s(self) -> int:
        if isinstance(self.wanted, AudioChannel):
            return media.SOUNDS_PER_S
        return self.wanted.frames_per_s

    @property
    def points(self) -> int:
        """Points of a spectrum in a second."""
        return 0 if isinstance(self.wanted, AudioChannel) else self.wanted.size * self.frames_per_s

    def is_followed_for(self, whom: str) -> bool:
        return any(viewer.on_behalf_of(number) == whom for viewer, number in self.followers)


class Decoding(NamedTuple):
    """What a decoder does with one radio, for the controller itself."""

    number: int
    device_id: str
    wanted: DecoderWork
    tell: Callable[[HeardOfWork], None]

    @property
    def message(self) -> media.MediaDown:
        return media.Decode(number=self.number, device_id=self.device_id, work=self.wanted)


class Taping(NamedTuple):
    """A channel of one radio that is recorded."""

    number: int
    device_id: str
    wanted: AudioChannel | DecoderChannel
    tell: Callable[[HeardForTape], None]
    pace: _Pace

    @property
    def message(self) -> media.MediaDown:
        number, device_id, wanted = self.number, self.device_id, self.wanted
        if isinstance(wanted, AudioChannel):
            return media.Record(number=number, device_id=device_id, sound=wanted)
        return media.Record(number=number, device_id=device_id, samples=wanted)


#: What the controller itself wants of a node. Nobody shares it.
Errand = Decoding | Taping


class Feeds:
    """All feeds, and the connections on which the nodes send them."""

    def __init__(self, registry: Registry, clock: Callable[[], float]) -> None:
        self._registry = registry
        self._clock = clock
        self._feeds: dict[int, Feed] = {}
        self._errands: dict[int, Errand] = {}
        self._last_number = 0
        self._links: dict[str, MediaLink] = {}
        registry.when_cut_off.append(self._node_cut_off)

    # --- those who look ---

    def follow(self, viewer: Viewer, number: int, device_id: str, view: SpectrumView) -> None:
        """Send this to the viewer under this number, or raise the refusal."""
        self._follow(viewer, number, device_id, view)
        viewer.outbox.open(number, view.frames_per_s)

    def listen(self, viewer: Viewer, number: int, device_id: str, channel: AudioChannel) -> None:
        """Send this sound to the viewer under this number, or raise the refusal. Whoever
        listens already hears the new channel in the place of the old one."""
        feed = viewer.watches.get(number)
        if (
            feed is not None
            and feed.is_sound
            and feed.device_id == device_id
            and len(feed.followers) == 1
            and self._same(device_id, channel) is None
        ):
            feed.wanted = channel
            link = self._link_of(feed)
            if link is not None:
                link.ask(feed)
            return
        self._follow(viewer, number, device_id, channel)
        viewer.outbox.open(number, media.SOUNDS_PER_S, media.KEPT_FOR_A_PAGE)
        silent = viewer.watches[number].silent
        if silent is not None:
            viewer.silent(number, silent.code, silent.detail)

    def _follow(
        self, viewer: Viewer, number: int, device_id: str, wanted: SpectrumView | AudioChannel
    ) -> None:
        self.unfollow(viewer, number)
        self._registry.radio(device_id)
        feed = self._feed(viewer.on_behalf_of(number), device_id, wanted)
        viewer.watches[number] = feed
        feed.followers[viewer, number] = -1

    def _same(self, device_id: str, wanted: SpectrumView | AudioChannel) -> Feed | None:
        return next(
            (
                feed
                for feed in self._feeds.values()
                if feed.device_id == device_id and feed.wanted == wanted
            ),
            None,
        )

    def _feed(self, whom: str, device_id: str, wanted: SpectrumView | AudioChannel) -> Feed:
        """The one that there is, or a new one, if this person may have it."""
        fresh = Feed(self._last_number + 1, device_id, wanted)
        # What is seen and what is heard are counted apart.
        alike = [feed for feed in self._feeds.values() if feed.is_sound == fresh.is_sound]
        of_radio = [feed for feed in alike if feed.device_id == device_id]
        theirs = [feed for feed in of_radio if feed.is_followed_for(whom)]
        feed = self._same(device_id, wanted) or fresh
        if feed in theirs:
            return feed
        if sum(one.points for one in theirs) + feed.points > MOST_POINTS:
            raise ContractError("too_many", "points in a second")
        most, most_of_one = MOST_VIEWS, MOST_OF_ONE_RADIO
        if feed.is_sound:
            most, most_of_one = MOST_CHANNELS, MOST_CHANNELS_OF_ONE
        # Whoever has nothing of a radio yet gets something of it, whatever others have.
        if len(theirs) >= most_of_one or (
            theirs and feed is fresh and (len(of_radio) >= most or len(alike) >= MOST_FEEDS)
        ):
            raise ContractError("too_many", "channels" if feed.is_sound else "different views")
        if feed is fresh:
            feed.number = self._next_number()
            self._feeds[feed.number] = feed
            link = self._link_of(feed)
            if link is not None:
                link.ask(feed)
        return feed

    def _next_number(self) -> int:
        self._last_number = (self._last_number + 1) % 2**32
        return self._last_number

    # --- decoders and recordings ---

    def decode(
        self, device_id: str, work: DecoderWork, tell: Callable[[HeardOfWork], None]
    ) -> Decoding:
        """Let a decoder work on this whenever the radio is open. What comes of it is told."""
        one = Decoding(self._next_number(), device_id, work, tell)
        self._send_out(one)
        return one

    def record(
        self,
        device_id: str,
        wanted: AudioChannel | DecoderChannel,
        tell: Callable[[HeardForTape], None],
    ) -> Taping:
        """Get this for a recording whenever the radio is open. What comes is told."""
        one = Taping(self._next_number(), device_id, wanted, tell, _Pace(media.SOUNDS_PER_S))
        self._send_out(one)
        return one

    def _send_out(self, one: Errand) -> None:
        self._errands[one.number] = one
        link = self._link_of(one)
        if link is not None:
            link.ask(one)

    def call_back(self, one: Errand) -> None:
        """This decoder or this recording is over."""
        if self._errands.pop(one.number, None) is not None:
            link = self._link_of(one)
            if link is not None:
                link.forget(one)

    # --- the end of a view ---

    def unfollow(self, viewer: Viewer, number: int) -> None:
        """Send no more of this."""
        feed = viewer.watches.pop(number, None)
        if feed is None:
            return
        viewer.outbox.close(number)
        viewer.take_back(number)
        del feed.followers[viewer, number]
        if not feed.followers:
            del self._feeds[feed.number]
            link = self._link_of(feed)
            if link is not None:
                link.forget(feed)

    def leave(self, viewer: Viewer) -> None:
        """This connection has ended."""
        for number in list(viewer.watches):
            self.unfollow(viewer, number)

    def tidy(self) -> None:
        """End the feeds of radios that are not there any more."""
        for feed in list(self._feeds.values()):
            if feed.device_id not in self._registry.radios:
                for viewer, number in list(feed.followers):
                    self.unfollow(viewer, number)
                    viewer.gone(number)

    # --- nodes ---

    def _link_of(self, feed: Feed | Errand) -> MediaLink | None:
        radio = self._registry.radios.get(feed.device_id)
        return None if radio is None else self._links.get(radio.row.node_id)

    async def serve_node(self, node_id: str, socket: web.WebSocketResponse) -> None:
        """Take what a node sends until the connection ends."""
        link = MediaLink(node_id, socket, self._frame, self._clock)
        writer = asyncio.create_task(link.write_until_over())
        try:
            row = self._registry.nodes.get(node_id)
            if row is None or row.admission is not Admission.ADMITTED:
                raise ContractError("node_not_admitted")
            before, self._links[node_id] = self._links.get(node_id), link
            if before is not None:
                before.end()
            for feed in self._feeds.values():
                if self._link_of(feed) is link:
                    feed.last = None
                    link.ask(feed)
            for one in self._errands.values():
                if self._link_of(one) is link:
                    link.ask(one)
            while (message := await link.receive()) is not None:
                if isinstance(message, media.Strongest):
                    self._strongest(link, message)
                elif message.number in self._errands:
                    self._of_errand(link, message)
                elif isinstance(message, media.Silent):
                    self._silent(link, message)
        except ContractError as exc:
            log.warning("the spectra of %s are cut off: %s", node_id, exc)
        finally:
            link.end()
            if self._links.get(node_id) is link:
                self._lose(link)
            await writer

    def _node_cut_off(self, node_id: str) -> None:
        """An administrator has shut this node out, or forgotten it."""
        link = self._links.get(node_id)
        if link is not None:
            self._lose(link)
            link.end()

    def _lose(self, link: MediaLink) -> None:
        """Nothing comes over this connection any more."""
        for one in list(self._errands.values()):
            if self._link_of(one) is link:
                one.tell(None)
        del self._links[link.node_id]

    def disconnect_all(self) -> None:
        for link in list(self._links.values()):
            link.end()

    def _heard_from(self, link: MediaLink, number: int) -> Feed | None:
        """The feed, if this node may say something about it."""
        feed = self._feeds.get(number)
        return feed if feed is not None and self._link_of(feed) is link else None

    def _frame(self, link: MediaLink, raw: bytes) -> None:
        """Pass a frame on to all who follow."""
        if is_piece(raw):
            piece = read_piece(raw)
            self._for_tape(link, raw, piece, piece.number, piece.sequence)
            return
        frame = decode_frame(raw)
        number, sequence = frame.stamp.subscription, frame.stamp.sequence
        if number in self._errands:
            self._for_tape(link, raw, frame, number, sequence)
            return
        feed = self._heard_from(link, number)
        if feed is None or feed.pace.is_too_fast(self._clock()):
            return
        if isinstance(frame, AudioFrame) is not feed.is_sound:
            raise ContractError("bad_frame", "kind")
        link.was_wanted(raw)
        link.note(("took", number), Took(number=number, sequence=sequence))
        step = 1 if feed.last is None else max(1, (sequence - feed.last) % 2**32)
        feed.last = sequence
        radio = self._registry.radios[feed.device_id]
        radio.skipped_frames = min(_MOST_COUNTED, radio.skipped_frames + step - 1)
        for (viewer, theirs), last in feed.followers.items():
            # Every follower has a count without holes but for the frames that it missed.
            count = (last + step) % 2**32
            feed.followers[viewer, theirs] = count
            viewer.show(theirs, count, numbered(raw, theirs, count))

    def _for_tape(
        self, link: MediaLink, raw: bytes, frame: Frame | Piece, number: int, sequence: int
    ) -> None:
        """A piece of a recording."""
        one = self._errands.get(number)
        if one is None or self._link_of(one) is not link:
            return
        if not isinstance(one, Taping) or isinstance(frame, SpectrumFrame):
            raise ContractError("bad_frame", "kind")
        if isinstance(frame, AudioFrame) is not isinstance(one.wanted, AudioChannel):
            raise ContractError("bad_frame", "kind")
        if one.pace.is_too_fast(self._clock()):
            return
        link.was_wanted(raw)
        link.note(("took", number), Took(number=number, sequence=sequence))
        one.tell(frame)

    def _of_errand(self, link: MediaLink, message: media.Silent | WorkerIs | Understood) -> None:
        one = self._errands[message.number]
        if self._link_of(one) is not link:
            return
        if isinstance(one, Decoding):
            one.tell(message)
            return
        if isinstance(message, media.Silent):
            one.tell(message)

    def _strongest(self, link: MediaLink, message: media.Strongest) -> None:
        feed = self._heard_from(link, message.number)
        if feed is not None and isinstance(feed.wanted, SpectrumView) and feed.wanted.peaks:
            for viewer, number in feed.followers:
                viewer.found(number, message.found)

    def _silent(self, link: MediaLink, message: media.Silent) -> None:
        feed = self._heard_from(link, message.number)
        if feed is not None and feed.is_sound:
            feed.silent = message
            for viewer, number in feed.followers:
                viewer.silent(number, message.code, message.detail)
