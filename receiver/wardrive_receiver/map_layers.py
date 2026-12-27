"""What the map is made of: the area in view, its counting grid, and drives.

Pure functions, no database and no I/O. ``database.py`` turns an
:class:`Area` into bound parameters and rows into the shapes built here.

**Names that ask not to be mapped.** A network whose name ends in ``_nomap``
or contains ``_optout`` asks location services to leave it out: the first is
the convention Google and Mozilla published, the second Microsoft's. The rule
is applied without regard to case, and there is no switch: such a network is
on no map layer, in no share-safe export and in no first-seen event. It stays
in the lists and in an evidence export, which are the operator's own record of
what was received. Here is the rule for one record's name; ``database.py``
extends it to the network's other records, which may lack the name.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise

EARTH_RADIUS_M = 6_371_008.8

MIN_ZOOM = 1
MAX_ZOOM = 19
# One count covers about this many screen pixels each way.
CELL_PIXELS = 40
# A view that needs more cells than this gets a coarser grid, never a cut one.
MAX_CELLS = 4000
# The technologies named in one count; any others are counted together. A
# label is whatever a node sent, so without a limit one upload could make the
# answer for every view that holds it too large to pass on.
MAX_CELL_LABELS = 8
OTHER_LABEL = "OTHER"

# A drive's line stops at a silence or a jump and starts again after it.
TRACK_MAX_SILENCE_S = 30 * 60
TRACK_MAX_HOP_M = 5_000
# Faster than this over more than TRACK_JITTER_M is a position error, not a drive.
TRACK_MAX_SPEED_MPS = 100
TRACK_JITTER_M = 200
# Standing still adds nothing to the line or to the distance. A parked
# receiver's fixes wander by several metres, all day: a step of 5 m made a
# night on the drive eight kilometres long.
TRACK_MIN_STEP_M = 25
# An upload whose positions all lie within this many degrees both ways, about
# 100 m, was recorded in one place. It is no drive, however long it lasted.
DRIVE_MIN_SPAN_DEG = 0.001
# Of the uploads that pass that test some still leave no line. So many are
# looked at for each drive asked for, and no more: each is read whole.
DRIVE_CANDIDATES = 5
MAX_TRACK_VERTICES = 2000


def asks_not_to_be_mapped(name: object) -> bool:
    """Whether a network's name asks to be left off maps.

    The same rule as ``OPTED_IN_SQL``; a test holds the two together.
    """
    if not isinstance(name, str):
        return False
    # As SQLite's LIKE sees it: up to a NUL, with ASCII case folded. A name
    # read from a fixed-length field can carry the NULs that filled it up.
    folded = name.split("\0", 1)[0].translate(_ASCII_LOWER)
    return folded.endswith("_nomap") or "_optout" in folded


_ASCII_LOWER = {code: code + 32 for code in range(ord("A"), ord("Z") + 1)}

# A constant SQL fragment, never input. COALESCE: NULL LIKE x is NULL, which a
# WHERE clause reads as false, and would drop every record without a name.
OPTED_IN_SQL = (
    r"COALESCE(ssid,'') NOT LIKE '%\_nomap' ESCAPE '\'"
    r" AND COALESCE(ssid,'') NOT LIKE '%\_optout%' ESCAPE '\'"
)
# What any map layer may show. Exactly 0, 0 is what a receiver writes while it
# has no fix, not a place anyone recorded. Also the WHERE clause of the two
# partial indexes that answer the map: a query must carry this text unchanged,
# and a change to it needs new index names, or old databases keep the old rule.
HAS_PLACE_SQL = "latitude IS NOT NULL AND longitude IS NOT NULL AND (latitude<>0 OR longitude<>0)"
MAPPABLE_SQL = f"{HAS_PLACE_SQL} AND map_excluded=0 AND {OPTED_IN_SQL}"


@dataclass(frozen=True, slots=True)
class Area:
    """A rectangle in degrees. ``west`` above ``east`` crosses the 180th meridian."""

    south: float
    west: float
    north: float
    east: float

    def where(self) -> tuple[str, list[float]]:
        """Constant SQL and its bound values. Only the operator differs."""
        join = "OR" if self.west > self.east else "AND"
        return (
            f"latitude>=? AND latitude<=? AND (longitude>=? {join} longitude<=?)",
            [self.south, self.north, self.west, self.east],
        )

    @property
    def width(self) -> float:
        return (self.east - self.west) % 360 or (360.0 if self.east != self.west else 0.0)


@dataclass(frozen=True, slots=True)
class Grid:
    """Cell sizes in degrees, counted from the south-west corner of the world."""

    lat_step: float
    lon_step: float


def grid_for(area: Area, zoom: int) -> Grid:
    """The counting grid for a view: about square on screen, and bounded.

    The grid is fixed to the world and not to the view, so moving the map does
    not reshuffle the counts. A cell's height follows the latitude, in bands of
    ten degrees for the same reason.
    """
    lon_step = 360 * CELL_PIXELS / (256 * 2**zoom)
    middle = abs(area.south + area.north) / 2
    band = min(85.0, math.floor(middle / 10) * 10 + 5)
    lat_step = lon_step * math.cos(math.radians(band))
    # An area cuts through the cells at its edges, and through one more where
    # the grid begins and ends, at the 180th meridian.
    while ((area.north - area.south) / lat_step + 2) * (area.width / lon_step + 3) > MAX_CELLS:
        lat_step *= 2
        lon_step *= 2
    return Grid(lat_step=lat_step, lon_step=lon_step)


def enclosing(
    south: float,
    west: float,
    north: float,
    east: float,
    least_eastern: float | None,
    greatest_western: float | None,
) -> dict[str, float]:
    """The narrowest rectangle round positions of which these are the extremes.

    ``least_eastern`` is the smallest longitude from 0 up and
    ``greatest_western`` the largest below 0. Positions on both sides of the
    180th meridian lie close together, though their longitudes are far apart:
    then ``west`` is the greater number, as in :class:`Area`.
    """
    if (
        least_eastern is not None
        and greatest_western is not None
        and 360 - least_eastern + greatest_western < east - west
    ):
        west, east = least_eastern, greatest_western
    return {"south": south, "west": west, "north": north, "east": east}


def fold_counts(counts: dict[str, int], limit: int = MAX_CELL_LABELS) -> dict[str, int]:
    """The ``limit`` largest counts, with the rest added up as ``OTHER``."""
    if len(counts) <= limit:
        return counts
    ranked = sorted(counts.items(), key=lambda entry: -entry[1])
    folded = dict(ranked[: limit - 1])
    rest = sum(count for _label, count in ranked[limit - 1 :])
    folded[OTHER_LABEL] = folded.get(OTHER_LABEL, 0) + rest
    return folded


def merge_cells(rows: Iterable[Sequence]) -> list[dict]:
    """One entry per cell from ``(row, column, radio_type, count, lat, lon)`` rows.

    A cell is placed where its records are, on average, and not at its centre:
    the count then sits on the street and not beside it.
    """
    cells: dict[tuple[int, int], dict] = {}
    for row, column, radio_type, count, lat, lon in rows:
        cell = cells.setdefault(
            (row, column), {"latitude": 0.0, "longitude": 0.0, "count": 0, "radio_types": {}}
        )
        cell["latitude"] += lat * count
        cell["longitude"] += lon * count
        cell["count"] += count
        cell["radio_types"][radio_type] = cell["radio_types"].get(radio_type, 0) + count
    for cell in cells.values():
        cell["latitude"] = round(cell["latitude"] / cell["count"], 6)
        cell["longitude"] = round(cell["longitude"] / cell["count"], 6)
        cell["radio_types"] = fold_counts(cell["radio_types"])
    return sorted(cells.values(), key=lambda cell: -cell["count"])


def distance_m(a: Sequence[float], b: Sequence[float]) -> float:
    """Great-circle distance between two ``(latitude, longitude)`` pairs."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def _seconds(value: object) -> float | None:
    """A stored time as seconds. One without a zone is read as UTC, as elsewhere."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
        return (when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp()
    except (ValueError, OverflowError):
        return None


def _apart(a: tuple[float, float, float], b: tuple[float, float, float]) -> bool:
    """Whether two ``(seconds, lat, lon)`` fixes cannot be one stretch of driving."""
    silence = b[0] - a[0]
    if silence > TRACK_MAX_SILENCE_S:
        return True
    hop = distance_m(a[1:], b[1:])
    if hop > TRACK_MAX_HOP_M:
        return True
    return hop > TRACK_JITTER_M and hop > TRACK_MAX_SPEED_MPS * max(silence, 1.0)


def split_track(fixes: Iterable[tuple[float, float, float]]) -> list[list[tuple[float, float]]]:
    """Stretches of driving from ``(seconds, lat, lon)`` fixes in time order.

    A line joining two drives, or two sides of a position error, would be on
    the map where nobody drove. A single stray fix is dropped, and the line
    goes on from before it. A stretch ends at its last fix, though that is
    less than a step from the one before.
    """
    stretches: list[list[tuple[float, float]]] = []
    current: list[tuple[float, float]] = []
    last: tuple[float, float, float] | None = None
    stray: tuple[float, float, float] | None = None

    def close() -> None:
        if len(current) > 1 and last is not None:
            if last[1:] != current[-1]:
                current.append(last[1:])
            stretches.append(current)

    def begin(*start: tuple[float, float, float]) -> None:
        nonlocal current, last, stray
        close()
        current = [start[0][1:]]
        last, stray = start[0], None
        for fix in start[1:]:
            extend(fix)

    def extend(fix: tuple[float, float, float]) -> None:
        nonlocal last
        # Standing still: the clock moves on, the line does not.
        if distance_m(current[-1], fix[1:]) >= TRACK_MIN_STEP_M:
            current.append(fix[1:])
        last = fix

    for fix in fixes:
        if last is None:
            begin(fix)
        elif not _apart(last, fix):
            stray = None
            extend(fix)
        elif stray is not None and not _apart(stray, fix):
            begin(stray, fix)
        else:
            stray = fix
    close()
    return stretches


def _triangle(a: Sequence[float], b: Sequence[float], c: Sequence[float]) -> float:
    """Twice the area of a small triangle, with longitude scaled to the latitude."""
    scale = math.cos(math.radians(b[0]))
    return abs((b[1] - a[1]) * scale * (c[0] - a[0]) - (c[1] - a[1]) * scale * (b[0] - a[0]))


def thin_track(
    stretches: list[list[tuple[float, float]]], limit: int = MAX_TRACK_VERTICES
) -> list[list[tuple[float, float]]]:
    """At most ``limit`` vertices over all stretches, dropping those that matter least.

    Visvalingam's method: the vertex that forms the smallest triangle with its
    neighbours goes first. The ends of a stretch always stay, so the result can
    exceed ``limit`` only where the stretches alone have more ends than that;
    then the shortest stretches go.
    """
    if 2 * len(stretches) > limit:
        keep = sorted(range(len(stretches)), key=lambda i: -len(stretches[i]))[: limit // 2]
        stretches = [stretches[i] for i in sorted(keep)]
    surplus = sum(len(line) for line in stretches) - limit
    if surplus <= 0:
        return stretches
    points = [vertex for line in stretches for vertex in line]
    before = list(range(-1, len(points) - 1))
    after = list(range(1, len(points) + 1))
    fixed: set[int] = set()
    start = 0
    for line in stretches:
        fixed.update((start, start + len(line) - 1))
        start += len(line)
    weight: dict[int, float] = {}

    def weigh(i: int) -> float:
        weight[i] = _triangle(points[before[i]], points[i], points[after[i]])
        return weight[i]

    heap = [(weigh(i), i) for i in range(len(points)) if i not in fixed]
    heapq.heapify(heap)
    dropped: set[int] = set()
    while surplus > 0 and heap:
        area, i = heapq.heappop(heap)
        if i in dropped or area != weight[i]:
            continue  # An older entry: the vertex has been weighed again since.
        dropped.add(i)
        surplus -= 1
        left, right = before[i], after[i]
        after[left], before[right] = right, left
        for j in (left, right):
            if j not in fixed:
                # Never lighter than what already went, or a curve would unravel.
                weight[j] = max(area, weigh(j))
                heapq.heappush(heap, (weight[j], j))
    out, start = [], 0
    for line in stretches:
        out.append([points[i] for i in range(start, start + len(line)) if i not in dropped])
        start += len(line)
    return out


def build_track(rows: Iterable[tuple[object, float, float]]) -> dict:
    """A drive as drawn: its stretches, their length, and when they began and ended.

    ``rows`` are ``(timestamp, latitude, longitude)``. One without a readable
    time has no place in an order, so it is left out.
    """
    fixes = sorted(
        (when, float(lat), float(lon))
        for when, lat, lon in ((_seconds(t), lat, lon) for t, lat, lon in rows)
        if when is not None
    )
    stretches = split_track(fixes)
    length = sum(distance_m(a, b) for line in stretches for a, b in pairwise(line))
    return {
        "distance_m": round(length),
        "segments": [
            [[round(lat, 5), round(lon, 5)] for lat, lon in line] for line in thin_track(stretches)
        ],
    }
