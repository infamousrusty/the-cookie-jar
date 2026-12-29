"""What live senders heard last and where they went: in memory only, for the page that shows it.

A page asks every few seconds. It says up to which number it knows everything, and gets what
is newer; a page that is opened in the middle of a drive gets all of it, in some steps. The
numbers begin again with each start of the receiver, so an answer names the run they are of.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .. import categories, lines
from ..map_layers import (
    TRACK_JITTER_M,
    TRACK_MAX_HOP_M,
    TRACK_MAX_SILENCE_S,
    TRACK_MAX_SPEED_MPS,
    TRACK_MIN_STEP_M,
    asks_not_to_be_mapped,
    distance_m,
)

#: So many devices are held, each for so long after it was last heard.
MAX_SHOWN = 5000
SHOWN_SECONDS = 6 * 3600.0
#: So many are in one answer.
MAX_ITEMS = 1000
#: The line of a sender has so many places at most. Then they are put twice as far apart.
MAX_PLACES = 1000

_KINDS = {"wifi": "ap", "ble": "bt"}
# These say themselves where they are, or nobody knows.
_MOVE_ALONE = ("aircraft", "ship", "station")


@dataclass(frozen=True, slots=True)
class About:
    """What the lists of the receiver make of a line (``database.py``)."""

    group: str = categories.UNKNOWN
    #: The detection, if it says more than which radio the line came with.
    what: str = ""
    maker: str = ""
    product: str = ""


@dataclass(slots=True)
class _Way:
    """Where a sender is, and the pieces of its line up to about there."""

    pieces: list[list[tuple[float, float]]] = field(default_factory=list)
    here: tuple[float, float] = (0.0, 0.0)
    at: float = 0.0
    heard: float = 0.0
    number: int = 0
    apart: float = TRACK_MIN_STEP_M

    def go(self, place: tuple[float, float], at: float) -> bool:
        """Whether the sender has moved."""
        if self.pieces:
            step, took = distance_m(self.here, place), at - self.at
            if step < TRACK_MIN_STEP_M or took < 0:
                return False
            is_error = step > TRACK_JITTER_M and step > TRACK_MAX_SPEED_MPS * max(took, 1.0)
            if is_error or took > TRACK_MAX_SILENCE_S or step > TRACK_MAX_HOP_M:
                self.pieces.append([])
        else:
            self.pieces.append([])
        self.here, self.at = place, at
        piece = self.pieces[-1]
        if not piece or distance_m(piece[-1], place) >= self.apart:
            piece.append(place)
        while sum(map(len, self.pieces)) > MAX_PLACES:
            self.apart *= 2
            # A piece has one place at least, so the oldest go if there are too many of them.
            self.pieces = [_thinned(piece, self.apart) for piece in self.pieces[-MAX_PLACES // 2 :]]
        return True


def _thinned(piece: list[tuple[float, float]], apart: float) -> list[tuple[float, float]]:
    kept = piece[:1]
    for place in piece[1:-1]:
        if distance_m(kept[-1], place) >= apart:
            kept.append(place)
    return kept + piece[1:][-1:]


class Shown:
    """The devices heard last, and the way of each sender."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._run = secrets.token_hex(8)
        self._number = 0
        self._items: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()
        self._ways: dict[str, _Way] = {}

    def moved(self, source_id: str, line: dict[str, Any]) -> None:
        """A sender says where it is, with whatever it heard there."""
        if (place := _place(line, "lat", "lon")) is None:
            return
        way = self._ways.setdefault(source_id, _Way())
        way.heard = self._clock()
        if way.go(place, line["ts"] / 1000):
            self._number += 1
            way.number = self._number

    def add(self, source_id: str, sender: str, line: dict[str, Any], about: About) -> None:
        kind = line["t"]
        one = line.get("mac") or line.get("id") or line.get("name_hex")
        key = (source_id, kind, line.get("model"), one)
        now = self._clock()
        before = self._items.pop(key, None)
        rssi = line.get("rssi")
        best = before["best"] if before else None
        levels = [level for level in (rssi, best) if level is not None]
        name = lines.text(line.get("ssid_hex") or line.get("name_hex")) or line.get("model") or ""
        name = name or (before["name"] if before else "")
        self._number += 1
        self._items[key] = {
            "ref": hashlib.sha256(repr(key).encode()).hexdigest()[:16],
            "from": sender,
            "source_id": source_id,
            "kind": _KINDS.get(kind, kind),
            "radio": lines.radio(line),
            "what": about.what,
            "group": about.group,
            "maker": about.maker,
            "product": about.product,
            "id": line.get("mac") or line.get("id") or "",
            "name": name,
            "detail": line.get("auth") or line.get("addr_type") or "",
            "channel": line.get("ch"),
            "rssi": rssi,
            "best": max(levels) if levels else None,
            "seen": (before["seen"] if before else 0) + line.get("n", 1),
            **_where(line, name, before),
            "first": before["first"] if before else now,
            "last": now,
            "number": self._number,
        }
        while len(self._items) > MAX_SHOWN:
            self._items.popitem(last=False)

    def count(self, source_id: str, within: float) -> dict[str, int]:
        """The devices of each group that a sender heard within so many seconds."""
        since = self._clock() - within
        return dict(
            Counter(
                item["group"]
                for item in self._items.values()
                if item["source_id"] == source_id and item["last"] >= since
            )
        )

    def forget(self, source_id: str) -> None:
        """Somebody deleted what a sender had sent."""
        self._ways.pop(source_id, None)
        for key in [key for key in self._items if key[0] == source_id]:
            del self._items[key]
        # Every page asks for everything again, or it would go on showing it.
        self._run = secrets.token_hex(8)

    def since(self, run: str = "", number: int = 0) -> dict[str, Any]:
        """What is newer than ``number`` of ``run``, the newest first, and how to go on."""
        now = self._clock()
        self._tidy(now)
        if run != self._run:
            number = 0
        newer = []
        for item in reversed(self._items.values()):
            if item["number"] <= number:
                break
            newer.append(item)
        has_more = len(newer) > MAX_ITEMS
        newer = newer[-MAX_ITEMS:]
        ways = [
            {"source_id": source_id, "segments": way.pieces, "latitude": way.here[0]}
            | {"longitude": way.here[1]}
            for source_id, way in self._ways.items()
            if way.number > number
        ]
        return {
            "run": self._run,
            # Of the ways all newer ones are in every answer.
            "number": newer[0]["number"] if has_more else self._number,
            "more": has_more,
            "items": [_with_ages(item, now) for item in newer],
            "ways": ways,
            "keep_seconds": round(SHOWN_SECONDS),
        }

    def _tidy(self, now: float) -> None:
        while self._items:
            key, oldest = next(iter(self._items.items()))
            if now - oldest["last"] < SHOWN_SECONDS:
                break
            del self._items[key]
        for source_id in [
            key for key, way in self._ways.items() if now - way.heard > SHOWN_SECONDS
        ]:
            del self._ways[source_id]


def _place(line: dict[str, Any], lat: str, lon: str) -> tuple[float, float] | None:
    """A place in a line, to about a metre. 0, 0 is what a receiver without a fix reports."""
    if lat not in line or lon not in line:
        return None
    place = (round(line[lat], 5), round(line[lon], 5))
    return None if place == (0.0, 0.0) else place


def _where(line: dict[str, Any], name: str, before: dict[str, Any] | None) -> dict[str, Any]:
    """Where to draw a device: where it says it is, or else where it was heard best."""
    was = (before["latitude"], before["longitude"]) if before else (None, None)
    place: tuple[float | None, float | None]
    if asks_not_to_be_mapped(name):
        place = (None, None)
    elif line["t"] in _MOVE_ALONE:
        # Heard from far away: where the receiver was says nothing about them.
        place = _place(line, "at_lat", "at_lon") or was
    elif (here := _place(line, "lat", "lon")) is None:
        place = was
    else:
        best = before["best"] if before else None
        is_better = best is None or line.get("rssi", -150) >= best
        place = here if was[0] is None or is_better else was
    return {"latitude": place[0], "longitude": place[1]}


def _with_ages(item: dict[str, Any], now: float) -> dict[str, Any]:
    shown = {key: value for key, value in item.items() if key not in ("first", "last", "number")}
    shown["first_age"] = round(now - item["first"], 1)
    shown["last_age"] = round(now - item["last"], 1)
    return shown
