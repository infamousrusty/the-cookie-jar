"""What a Biscuit has heard lately: one entry for each device, in memory only.

A scan reports the same access point or Bluetooth device many times a minute.
The interface shows a list of devices, not that stream, so each report updates
the entry of its device: the latest signal, the strongest, how often and how
long ago.

The entries are personal data, and are treated as such:

* nothing is written to disk, published or logged. The table is gone with the
  process, and :meth:`HeardTable.clear` empties it at once;
* an entry is dropped ``KEEP_SECONDS`` after its device was last heard. Each
  report and each reading sees to that, and whoever owns the table calls
  :meth:`HeardTable.expire` every ``EXPIRE_EVERY_SECONDS`` for when there is
  neither;
* the table never holds more than ``MAX_ENTRIES`` devices: past that, the one
  not heard for longest makes room. What was found, what a search reported as
  any other device, and the frames that disconnect have places of their own
  (``MAX_FOUND``, ``MAX_SEARCHED``, ``MAX_DISCONNECTS``), so that a street full
  of phones does not push out the one camera;
* a Bluetooth device, a Wi-Fi client or a detection is shown under the
  identifier the operator's MAC mode gives it, which the caller passes in. The
  address itself is used only to find its entry again, as a hash under a key
  that lives as long as the table, and is not kept;
* a client that asks for networks by name gives away where its owner has been.
  Only the last ``MAX_ASKS`` names are kept with it, each for ``KEEP_SECONDS``
  after it was last asked for, however long the client itself stays;
* to whom a disconnect frame was addressed is kept as "everyone" or "one
  device", never the address. Who sent one is kept for a minute more, as such a
  hash, to tell how many came at once.

Names come from other people's radios: they are cut to a length and to
printable characters here, and are still untrusted text to whatever shows them.

Pure, apart from the clock. Safe to use from the serial reader's thread and the
event loop at once.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .parser import (
    DETECTIONS,
    PWNAGOTCHI,
    APObservation,
    BTObservation,
    Detection,
    DisconnectObservation,
    FrameCounts,
    ProbeObservation,
    STAObservation,
)

BLUETOOTH = "bt"
ACCESS_POINT = "ap"
STATION = "sta"
FOUND = "find"  # something a scan was looking for; ``what`` says which
KINDS = (BLUETOOTH, ACCESS_POINT, STATION, FOUND)
DISCONNECT = "disconnect"
FINDS = (*DETECTIONS, DISCONNECT)

# What an entry's place in the table is taken from.
_DEVICES, _FOUND, _SEARCHED, _DISCONNECTS = "devices", "found", "searched", "disconnects"
PLACES = (_DEVICES, _FOUND, _SEARCHED, _DISCONNECTS)
MAX_ENTRIES = 500
MAX_FOUND = 100
# Apart from what was found: firmware that does not know a kind of device
# reports all of them when it is asked to look for that kind.
MAX_SEARCHED = 100
MAX_DISCONNECTS = 50
KEEP_SECONDS = 1800.0
EXPIRE_EVERY_SECONDS = 60.0
# A network name is at most 32 bytes. A Bluetooth name can be longer, and the
# first part of it is what an operator recognises it by.
_MAX_NAME = 64
_MAX_DETAIL = 64
# A network name is at most 32 bytes on the air.
_MAX_NETWORK = 32
MAX_ASKS = 3
# Frames that disconnect are counted by the minute: a network sends a few now
# and then, and many at once are how an attack looks. To the vendor, that is
# more than this many.
_BURST_SECONDS = 60.0
MANY_DISCONNECTS = 10
_MAX_BURST = 200
# ``detail`` of a client that was heard asking for a network.
ASKED = "asked"


def _printable(text: str, limit: int) -> str:
    return "".join(ch for ch in text if ch.isprintable()).strip()[:limit]


@dataclass(slots=True)
class _Entry:
    ref: str  # stands for the device in this table, and nowhere else
    kind: str
    what: str
    shown_id: str
    name: str
    detail: str
    channel: int | None
    band: str
    network: str
    asks: tuple[tuple[str, float], ...]  # with when it last asked, newest first
    found_by: str
    burst: int  # how many of these came within the last minute that had too many
    burst_at: float
    place: str
    rssi: int | None
    best: int | None
    seen: int
    first: float
    last: float


class HeardTable:
    """The devices one Biscuit has heard, most recently heard last."""

    def __init__(
        self,
        *,
        max_entries: int = MAX_ENTRIES,
        keep_seconds: float = KEEP_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._keep = keep_seconds
        self._clock = clock
        self._key = secrets.token_bytes(16)
        self._places = {
            _DEVICES: max_entries,
            _FOUND: MAX_FOUND,
            _SEARCHED: MAX_SEARCHED,
            _DISCONNECTS: MAX_DISCONNECTS,
        }
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        # The places that had to make room for something newer.
        self._full: set[str] = set()
        # When, and from whom (a hash, like the references).
        self._disconnects: deque[tuple[float, str]] = deque(maxlen=_MAX_BURST)
        self._frames: tuple[FrameCounts, float] | None = None
        self._lock = threading.Lock()

    # -- reports ----------------------------------------------------------------

    def bluetooth(self, obs: BTObservation, shown_id: str, *, looked_for: str = "") -> None:
        """A Bluetooth device. ``looked_for``: the topic (``scans``) that it was found for."""
        self._note(
            BLUETOOTH,
            obs.mac,
            shown_id,
            obs.name or obs.identifier,
            obs.dev_type,
            rssi=obs.rssi,
            found_by=looked_for,
        )

    def access_point(self, obs: APObservation) -> None:
        self._note(
            ACCESS_POINT,
            obs.bssid,
            obs.bssid,
            obs.ssid,
            obs.security,
            rssi=obs.rssi,
            channel=obs.channel,
            band=obs.band,
        )

    def station(self, obs: STAObservation, shown_id: str) -> None:
        """A Wi-Fi client. One reported without an address cannot be told apart: left out."""
        if obs.mac:
            self._note(
                STATION,
                obs.mac,
                shown_id,
                "",
                "",
                rssi=obs.rssi,
                channel=obs.channel,
                band=obs.band,
                network=obs.bssid or "",
            )

    def probe(self, obs: ProbeObservation, shown_id: str) -> None:
        """A Wi-Fi client asking for a network: the client's entry, and what it asked for."""
        self._note(
            STATION,
            obs.mac,
            shown_id,
            "",
            ASKED,
            rssi=obs.rssi,
            channel=obs.channel,
            band=obs.band,
            asks=obs.ssid,
        )

    def detection(self, obs: Detection, shown_id: str) -> None:
        # Every Pwnagotchi sends from the same address and is known by its name.
        one = f"{obs.mac}>{obs.name}" if obs.what == PWNAGOTCHI else obs.mac
        self._note(
            FOUND,
            one,
            shown_id,
            obs.name,
            obs.detail,
            what=obs.what,
            rssi=obs.rssi,
            channel=obs.channel,
            band=obs.band,
        )

    def disconnect(self, obs: DisconnectObservation, shown_id: str) -> None:
        """Frames that tell devices to leave a network: an entry for each sender and network.

        ``shown_id`` is the sender's. Those for everyone and those for one device
        are told apart, since only the first are always worth a look.
        """
        to = "all" if obs.to_all else "one"
        self._note(
            FOUND,
            f"{obs.source}>{obs.bssid}>{to}",
            shown_id,
            "",
            f"{obs.frame} {to}",
            what=DISCONNECT,
            rssi=obs.rssi,
            channel=obs.channel,
            band=obs.band,
            network=obs.bssid,
            sender=obs.source,
        )

    def count_frames(self, counts: FrameCounts) -> None:
        """The Biscuit's own totals since its scan began; each report replaces the last."""
        with self._lock:
            self._frames = (counts, self._clock())

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._full.clear()
            self._disconnects.clear()
            self._frames = None

    def expire(self) -> None:
        """Forget what was last heard too long ago, with nobody reporting or reading."""
        with self._lock:
            now = self._clock()
            self._expire(now)
            self._forget_disconnects(now)
            for entry in self._entries.values():
                entry.asks = self._still_asked(entry, now)

    # -- reading ----------------------------------------------------------------

    def __len__(self) -> int:
        with self._lock:
            self._expire(self._clock())
            return len(self._entries)

    def snapshot(self, limit: int) -> dict[str, Any]:
        """The ``limit`` most recently heard entries, newest first, as plain JSON types.

        What was found or disconnects is among them before any other device is.
        Times are ages in seconds: the reader's clock need not agree with this one.
        ``total`` counts every entry, so a reader can say that it shows a part.
        """
        with self._lock:
            now = self._clock()
            self._expire(now)
            newest = self._newest(max(0, limit))
            return {
                "items": [
                    {
                        "ref": e.ref,
                        "kind": e.kind,
                        "what": e.what,
                        "id": e.shown_id,
                        "name": e.name,
                        "detail": e.detail,
                        "channel": e.channel,
                        "band": e.band,
                        "network": e.network,
                        "asks": [name for name, _ in self._still_asked(e, now)],
                        "found_by": e.found_by,
                        **self._last_burst(e, now),
                        "rssi": e.rssi,
                        "best": e.best,
                        "seen": e.seen,
                        "first_age": round(max(0.0, now - e.first), 1),
                        "last_age": round(max(0.0, now - e.last), 1),
                    }
                    for e in newest
                ],
                "total": len(self._entries),
                "full": [place for place in PLACES if place in self._full],
                "keep_seconds": round(self._keep),
                "frames": self._frame_counts(now),
            }

    # -- internals ----------------------------------------------------------------

    def _ref(self, text: str) -> str:
        message = text.encode("utf-8", "surrogatepass")
        return hashlib.blake2b(message, key=self._key, digest_size=8).hexdigest()

    def _newest(self, limit: int) -> list[_Entry]:
        newest = list(reversed(self._entries.values()))
        first = [e.ref for e in newest if e.place != _DEVICES][:limit]
        devices = [e.ref for e in newest if e.place == _DEVICES][: limit - len(first)]
        shown = {*first, *devices}
        return [e for e in newest if e.ref in shown]

    def _still_asked(self, entry: _Entry, now: float) -> tuple[tuple[str, float], ...]:
        return tuple((name, at) for name, at in entry.asks if now - at < self._keep)

    def _make_room(self, place: str) -> None:
        """For one more: the one of its kind heard longest ago goes when there is none."""
        same = [ref for ref, entry in self._entries.items() if entry.place == place]
        if len(same) >= self._places[place]:
            del self._entries[same[0]]
            self._full.add(place)

    def _last_burst(self, entry: _Entry, now: float) -> dict[str, Any]:
        if not entry.burst or now - entry.burst_at >= self._keep:
            return {"burst": 0, "burst_age": None}
        return {"burst": entry.burst, "burst_age": round(max(0.0, now - entry.burst_at), 1)}

    def _burst(self, sender: str, now: float) -> int:
        """How many frames that disconnect came from ``sender`` within a minute, with this one."""
        who = self._ref(sender)
        self._forget_disconnects(now)
        self._disconnects.append((now, who))
        return sum(1 for _, by in self._disconnects if by == who)

    def _forget_disconnects(self, now: float) -> None:
        while self._disconnects and now - self._disconnects[0][0] >= _BURST_SECONDS:
            self._disconnects.popleft()

    def _note(
        self,
        kind: str,
        address: str,
        shown_id: str,
        name: str,
        detail: str,
        *,
        rssi: int | None,
        channel: int | None = None,
        band: str = "",
        network: str = "",
        what: str = "",
        asks: str = "",
        found_by: str = "",
        sender: str = "",
    ) -> None:
        ref = self._ref(f"{kind}{what}:{address.upper()}")
        place = _DEVICES
        if sender:
            place = _DISCONNECTS
        elif kind == FOUND:
            place = _FOUND
        elif found_by:
            place = _SEARCHED
        name, detail = _printable(name, _MAX_NAME), _printable(detail, _MAX_DETAIL)
        asks = _printable(asks, _MAX_NETWORK)
        with self._lock:
            now = self._clock()
            # First, so that a device heard again after its time is a new entry
            # and does not bring its old name and signal back.
            self._expire(now)
            burst = self._burst(sender, now) if sender else 0
            if burst <= MANY_DISCONNECTS:
                burst = 0
            entry = self._entries.get(ref)
            if entry is None:
                self._make_room(place)
                self._entries[ref] = _Entry(
                    ref=ref,
                    kind=kind,
                    what=what,
                    shown_id=shown_id,
                    name=name,
                    detail=detail,
                    channel=channel,
                    band=band,
                    network=network,
                    asks=((asks, now),) if asks else (),
                    found_by=found_by,
                    burst=burst,
                    burst_at=now,
                    place=place,
                    rssi=rssi,
                    best=rssi,
                    seen=1,
                    first=now,
                    last=now,
                )
                return
            # A device does not say its name every time; keep the one it gave.
            entry.name = name or entry.name
            entry.detail = detail or entry.detail
            entry.shown_id = shown_id
            if channel is not None:
                entry.channel, entry.band = channel, band
            entry.network = network or entry.network
            if asks:
                others = (one for one in self._still_asked(entry, now) if one[0] != asks)
                entry.asks = ((asks, now), *others)[:MAX_ASKS]
            if rssi is not None:
                entry.rssi = rssi
                entry.best = rssi if entry.best is None else max(entry.best, rssi)
            if place != _DEVICES and entry.place == _DEVICES:
                # Heard before, and now found by a scan that was looking for it.
                self._make_room(place)
                entry.place = place
            entry.found_by = found_by or entry.found_by
            if burst:
                same = now - entry.burst_at < _BURST_SECONDS
                entry.burst = max(entry.burst, burst) if same else burst
                entry.burst_at = now
            entry.seen += 1
            entry.last = now
            self._entries.move_to_end(ref)

    def _frame_counts(self, now: float) -> dict[str, Any] | None:
        if self._frames is None:
            return None
        counts, at = self._frames
        return {
            "beacons": counts.beacons,
            "probes": counts.probes,
            "deauths": counts.deauths,
            "data": counts.data,
            "eapol": counts.eapol,
            "weakest": counts.weakest,
            "strongest": counts.strongest,
            "age": round(max(0.0, now - at), 1),
        }

    def _expire(self, now: float) -> None:
        """Drop what was last heard too long ago. Those are first: stop at one that stays."""
        if self._frames is not None and now - self._frames[1] >= self._keep:
            self._frames = None
        while self._entries:
            ref, entry = next(iter(self._entries.items()))
            if now - entry.last < self._keep:
                return
            del self._entries[ref]
            # Whatever of its kind made room was last heard before this one, so
            # its time would be over too: nothing is missing any more.
            self._full.discard(entry.place)
