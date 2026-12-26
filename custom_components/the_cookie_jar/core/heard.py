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
* the table never holds more than ``MAX_ENTRIES``: past that, the device not
  heard for longest makes room;
* a Bluetooth device or a Wi-Fi client is shown under the identifier the
  operator's MAC mode gives it, which the caller passes in. The address itself
  is used only to find its entry again, as a hash under a key that lives as
  long as the table, and is not kept.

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
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .parser import APObservation, BTObservation, STAObservation

BLUETOOTH = "bt"
ACCESS_POINT = "ap"
STATION = "sta"
KINDS = (BLUETOOTH, ACCESS_POINT, STATION)

MAX_ENTRIES = 500
KEEP_SECONDS = 1800.0
EXPIRE_EVERY_SECONDS = 60.0
# A network name is at most 32 bytes. A Bluetooth name can be longer, and the
# first part of it is what an operator recognises it by.
_MAX_NAME = 64
_MAX_DETAIL = 32


def _printable(text: str, limit: int) -> str:
    return "".join(ch for ch in text if ch.isprintable()).strip()[:limit]


@dataclass(slots=True)
class _Entry:
    ref: str  # stands for the device in this table, and nowhere else
    kind: str
    shown_id: str
    name: str
    detail: str
    channel: int | None
    band: str
    network: str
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
        self._max = max_entries
        self._keep = keep_seconds
        self._clock = clock
        self._key = secrets.token_bytes(16)
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._crowded_out = 0
        self._lock = threading.Lock()

    # -- reports ----------------------------------------------------------------

    def bluetooth(self, obs: BTObservation, shown_id: str) -> None:
        self._note(BLUETOOTH, obs.mac, shown_id, obs.name, obs.dev_type, rssi=obs.rssi)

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

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._crowded_out = 0

    def expire(self) -> None:
        """Forget what was last heard too long ago, with nobody reporting or reading."""
        with self._lock:
            self._expire(self._clock())

    # -- reading ----------------------------------------------------------------

    def __len__(self) -> int:
        with self._lock:
            self._expire(self._clock())
            return len(self._entries)

    def snapshot(self, limit: int) -> dict[str, Any]:
        """The ``limit`` most recently heard entries, newest first, as plain JSON types.

        Times are ages in seconds: the reader's clock need not agree with this one.
        ``total`` counts every entry, so a reader can say that it shows a part.
        """
        with self._lock:
            now = self._clock()
            self._expire(now)
            newest = list(reversed(self._entries.values()))[: max(0, limit)]
            return {
                "items": [
                    {
                        "ref": e.ref,
                        "kind": e.kind,
                        "id": e.shown_id,
                        "name": e.name,
                        "detail": e.detail,
                        "channel": e.channel,
                        "band": e.band,
                        "network": e.network,
                        "rssi": e.rssi,
                        "best": e.best,
                        "seen": e.seen,
                        "first_age": round(max(0.0, now - e.first), 1),
                        "last_age": round(max(0.0, now - e.last), 1),
                    }
                    for e in newest
                ],
                "total": len(self._entries),
                "crowded_out": self._crowded_out,
                "keep_seconds": round(self._keep),
            }

    # -- internals ----------------------------------------------------------------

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
    ) -> None:
        message = f"{kind}:{address.upper()}".encode("utf-8", "surrogatepass")
        ref = hashlib.blake2b(message, key=self._key, digest_size=8).hexdigest()
        name, detail = _printable(name, _MAX_NAME), _printable(detail, _MAX_DETAIL)
        with self._lock:
            now = self._clock()
            # First, so that a device heard again after its time is a new entry
            # and does not bring its old name and signal back.
            self._expire(now)
            entry = self._entries.get(ref)
            if entry is None:
                if len(self._entries) >= self._max:
                    self._entries.popitem(last=False)
                    self._crowded_out += 1
                self._entries[ref] = _Entry(
                    ref=ref,
                    kind=kind,
                    shown_id=shown_id,
                    name=name,
                    detail=detail,
                    channel=channel,
                    band=band,
                    network=network,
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
            if rssi is not None:
                entry.rssi = rssi
                entry.best = rssi if entry.best is None else max(entry.best, rssi)
            entry.seen += 1
            entry.last = now
            self._entries.move_to_end(ref)

    def _expire(self, now: float) -> None:
        """Drop what was last heard too long ago. Those are first: stop at one that stays."""
        while self._entries:
            ref, entry = next(iter(self._entries.items()))
            if now - entry.last < self._keep:
                return
            del self._entries[ref]
            # Whatever made room was last heard before this one, so its time
            # would be over too: the table is no longer short of anything.
            self._crowded_out = 0
