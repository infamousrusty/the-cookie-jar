"""What the map is made of: names left off it, the counting grid, and drives.

Every position here is made up, in open water.
"""

from __future__ import annotations

import itertools
import json
import math
import random
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from wardrive_receiver import map_layers
from wardrive_receiver.map_layers import (
    MAPPABLE_SQL,
    MAX_CELL_LABELS,
    MAX_CELLS,
    MAX_TRACK_VERTICES,
    MAX_ZOOM,
    MIN_ZOOM,
    OPTED_IN_SQL,
    Area,
    asks_not_to_be_mapped,
    build_track,
    distance_m,
    enclosing,
    fold_counts,
    grid_for,
    merge_cells,
    split_track,
    thin_track,
)

BEGAN = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
# One step of about 11 m along a meridian.
STEP = 1e-4


# -- names that ask not to be mapped --------------------------------------------


@pytest.mark.parametrize(
    ("name", "asks"),
    [
        ("Home_nomap", True),
        ("Home_NoMap", True),
        ("_nomap", True),
        ("Home_optout", True),
        ("Home_optout_nomap", True),
        ("a_OPTOUT_b", True),
        # A fixed-length name field, filled up with NULs.
        ("Home_nomap\0\0\0", True),
        ("Home\0_nomap", False),
        # The first is a suffix only, and the underscore is part of both.
        ("Home_nomap_5G", False),
        ("Homenomap", False),
        ("Home-optout", False),
        ("Home nomap", False),
        ("", False),
        (None, False),
        (5, False),
    ],
)
def test_names_that_ask_not_to_be_mapped(name, asks):
    assert asks_not_to_be_mapped(name) is asks


def _sql_says(names):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE o(n INTEGER, ssid TEXT)")
    db.executemany("INSERT INTO o VALUES(?,?)", enumerate(names))
    shown = {row[0] for row in db.execute(f"SELECT n FROM o WHERE {OPTED_IN_SQL}")}
    db.close()
    return [n not in shown for n in range(len(names))]


@given(
    st.lists(
        st.one_of(
            st.none(),
            st.text(max_size=12),
            # Near misses: the words themselves in every shape around the rule.
            st.lists(
                st.sampled_from(
                    ["_nomap", "_optout", "_NOMAP", "_oPtOuT", "nomap", "_", "%", "x", "İ", "\0"]
                ),
                max_size=4,
            ).map("".join),
        ),
        min_size=1,
        max_size=8,
    )
)
def test_the_two_forms_of_the_rule_agree(names):
    """``OPTED_IN_SQL`` in a query and the function in code must never differ."""
    assert _sql_says(names) == [asks_not_to_be_mapped(name) for name in names]


def test_what_a_map_may_show():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE o(n, latitude, longitude, map_excluded, ssid)")
    db.executemany(
        "INSERT INTO o VALUES(?,?,?,?,?)",
        [
            ("shown", 10.0, -30.0, 0, "Harbour"),
            ("unnamed", 10.0, -30.0, 0, None),
            ("equator", 0.0, -30.0, 0, None),
            ("meridian", 10.0, 0.0, 0, None),
            ("no fix", 0.0, 0.0, 0, None),
            ("no position", None, None, 0, None),
            ("left off", 10.0, -30.0, 1, None),
            ("asked", 10.0, -30.0, 0, "Harbour_nomap"),
        ],
    )
    shown = {row[0] for row in db.execute(f"SELECT n FROM o WHERE {MAPPABLE_SQL}")}
    assert shown == {"shown", "unnamed", "equator", "meridian"}


# -- the area and its grid ---------------------------------------------------------


def _inside(area, points):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE o(latitude REAL, longitude REAL)")
    db.executemany("INSERT INTO o VALUES(?,?)", points)
    where, args = area.where()
    return db.execute(f"SELECT latitude,longitude FROM o WHERE {where}", args).fetchall()


def test_an_area_across_the_180th_meridian():
    points = [(10.0, 179.5), (10.0, -179.5), (10.0, 0.0), (30.0, 179.5)]
    assert _inside(Area(0, 179, 20, -179), points) == points[:2]
    assert _inside(Area(0, -10, 20, 10), points) == points[2:3]
    assert Area(0, 179, 20, -179).width == 2
    assert Area(0, -180, 20, 180).width == 360


@given(
    south=st.floats(-90, 89),
    height=st.floats(0.0001, 180),
    west=st.floats(-180, 180),
    width=st.floats(0.0001, 359.9),
    zoom=st.integers(MIN_ZOOM, MAX_ZOOM),
)
def test_the_grid_is_bounded_whatever_is_asked(south, height, west, width, zoom):
    east = (west + width + 180) % 360 - 180
    area = Area(south, west, min(90.0, south + height), east)
    grid = grid_for(area, zoom)

    def touched(low, high, step):
        return int(high / step) - int(low / step) + 1

    rows = touched(area.south + 90, area.north + 90, grid.lat_step)
    if area.west > area.east:
        # The grid begins at the 180th meridian, so both sides have cells there.
        columns = touched(area.west + 180, 360, grid.lon_step)
        columns += touched(0, area.east + 180, grid.lon_step)
    else:
        columns = touched(area.west + 180, area.east + 180, grid.lon_step)
    assert rows * columns <= MAX_CELLS


def test_the_grid_does_not_move_with_the_view():
    here = grid_for(Area(9, -31, 11, -29), 10)
    moved = grid_for(Area(9.3, -31.2, 11.3, -29.2), 10)
    assert here == moved
    # Twice as fine one level closer, and about square on screen.
    closer = grid_for(Area(9.5, -30.5, 10.5, -29.5), 11)
    assert closer.lon_step == pytest.approx(here.lon_step / 2)
    assert here.lat_step == pytest.approx(here.lon_step * math.cos(math.radians(15)))


def test_cells_are_summed_over_technologies_and_sit_where_the_records_are():
    cells = merge_cells(
        [
            (1, 1, "WIFI", 3, 10.0, -30.0),
            (1, 1, "BLE", 1, 10.4, -30.4),
            (2, 1, "BLE", 9, 11.0, -30.0),
        ]
    )
    assert [cell["count"] for cell in cells] == [9, 4]
    assert cells[1] == {
        "latitude": 10.1,
        "longitude": -30.1,
        "count": 4,
        "radio_types": {"WIFI": 3, "BLE": 1},
    }


def test_a_count_names_a_few_technologies_and_still_adds_up():
    counts = {f"MADE_UP_{i}": i for i in range(1, 50)}
    (cell,) = merge_cells((1, 1, label, count, 10.0, -30.0) for label, count in counts.items())
    assert len(cell["radio_types"]) == MAX_CELL_LABELS
    assert sum(cell["radio_types"].values()) == cell["count"] == sum(counts.values())
    assert cell["radio_types"]["MADE_UP_49"] == 49
    # Few enough are left as they are, and a label of that name is not lost.
    assert fold_counts({"WIFI": 2, "OTHER": 1}, 2) == {"WIFI": 2, "OTHER": 1}
    assert fold_counts({"OTHER": 9, "WIFI": 2, "BLE": 1}, 2) == {"OTHER": 12}


@pytest.mark.parametrize(
    ("longitudes", "west", "east"),
    [
        ([179.98, -179.97], 179.98, -179.97),
        # Two far places are shown the short way round, whichever that is.
        ([-122.0, 151.0], 151.0, -122.0),
        ([-100.0, 20.0], -100.0, 20.0),
        ([-1.5, 0.2], -1.5, 0.2),
        ([10.0, 20.0], 10.0, 20.0),
        ([-20.0, -10.0], -20.0, -10.0),
        ([5.0], 5.0, 5.0),
    ],
)
def test_the_rectangle_round_positions_is_the_narrowest(longitudes, west, east):
    found = enclosing(
        -1.0,
        min(longitudes),
        1.0,
        max(longitudes),
        min((lon for lon in longitudes if lon >= 0), default=None),
        max((lon for lon in longitudes if lon < 0), default=None),
    )
    assert found == {"south": -1.0, "west": west, "north": 1.0, "east": east}


# -- drives --------------------------------------------------------------------------


def _drive(count, *, start=0.0, lat=10.0, lon=-30.0, every=1.0):
    return [(start + i * every, lat + i * STEP, lon) for i in range(count)]


def _spans(stretches):
    return [(line[0], line[-1]) for line in stretches]


def test_one_drive_is_one_line_of_the_right_length():
    fixes = _drive(101)
    (line,) = split_track(fixes)
    assert _spans([line]) == [((10.0, -30.0), (pytest.approx(10.01), -30.0))]
    length = sum(distance_m(a, b) for a, b in itertools.pairwise(line))
    assert length == pytest.approx(1112, rel=0.002)


def test_a_long_silence_ends_the_line():
    first = _drive(50)
    # A short stop is one drive; half an hour and a bit is two.
    for silence, lines in ((29 * 60, 1), (31 * 60, 2)):
        second = _drive(50, start=first[-1][0] + silence, lat=first[-1][1])
        assert len(split_track(first + second)) == lines


def test_a_jump_ends_the_line():
    first = _drive(50)
    # 11 km on, two minutes later: neither far too fast nor silent, but far.
    assert len(split_track(first + _drive(50, start=170, lat=10.1))) == 2
    # 1.1 km in one second is a position error, not a drive.
    assert len(split_track(first + _drive(50, start=50, lat=10.015))) == 2


def test_a_single_stray_fix_is_dropped_and_the_line_goes_on():
    fixes = _drive(100)
    fixes[50] = (50.0, 10.5, -30.5)
    (line,) = split_track(fixes)
    assert _spans([line]) == [((10.0, -30.0), fixes[-1][1:])]
    assert all(lat < 10.02 for lat, _lon in line)
    # At the very start, too, the drive that follows is whole.
    fixes = [(0.0, 11.0, -31.0), *_drive(100, start=1)]
    (line,) = split_track(fixes)
    assert _spans([line]) == [(fixes[1][1:], fixes[-1][1:])]


def _wander(seconds: int, metres: float, *, lasting: float = 60.0) -> list[tuple]:
    """Fixes of a parked receiver, one a second, that drift as real ones do.

    Not independent noise: an error of ``metres`` lasts for about ``lasting``
    seconds, so the position walks about.
    """
    chance = random.Random(4)
    keep = math.exp(-1 / lasting)
    push = metres * math.sqrt(1 - keep * keep)
    north = east = 0.0
    fixes = []
    for second in range(seconds):
        north = north * keep + chance.gauss(0, push)
        east = east * keep + chance.gauss(0, push)
        fixes.append((float(second), 10.0 + north / 111_195, -30.0 + east / 109_500))
    return fixes


@pytest.mark.parametrize("metres", [3, 5])
def test_standing_still_adds_no_distance(metres):
    parked = _wander(8 * 3600, metres)
    length = sum(
        distance_m(a, b) for line in split_track(parked) for a, b in itertools.pairwise(line)
    )
    # A step of 5 m made kilometres of this.
    assert length < 300
    # Driving off afterwards is measured from there, to its last fix.
    leaves = _drive(200, start=len(parked))
    length = build_track(
        ((BEGAN + timedelta(seconds=when)).isoformat(), lat, lon)
        for when, lat, lon in parked[-600:] + leaves
    )["distance_m"]
    assert 2200 <= length <= 2270


def test_a_line_is_thinned_to_what_can_be_seen():
    corner = [(0.0, i * STEP) for i in range(3000)] + [
        (i * STEP, 2999 * STEP) for i in range(1, 3000)
    ]
    (line,) = thin_track([corner], 50)
    assert len(line) == 50
    assert line[0] == corner[0] and line[-1] == corner[-1]
    # The corner is the one vertex that matters.
    assert corner[2999] in line


def test_thinning_never_gives_more_than_it_was_asked_for():
    short = [[(i, 0.0), (i, 1.0)] for i in range(200)]
    longer = [(500 + math.sin(i), i * 0.1) for i in range(80)]
    lines = thin_track([*short, longer], 100)
    assert sum(len(line) for line in lines) <= 100
    # The longest stretches stay, in the order they were driven.
    assert lines[-1][0] == longer[0] and lines[-1][-1] == longer[-1]


@given(
    st.lists(
        st.lists(st.tuples(st.floats(-1, 1), st.floats(-1, 1)), min_size=2, max_size=30),
        max_size=6,
    ),
    st.integers(2, 60),
)
def test_thinning_keeps_ends_and_order(stretches, limit):
    out = thin_track(stretches, limit)
    assert sum(len(line) for line in out) <= max(limit, 2 * len(out))
    for line in out:
        assert any(
            line[0] == whole[0] and line[-1] == whole[-1] and _is_subsequence(line, whole)
            for whole in stretches
        )


def _is_subsequence(part, whole):
    rest = iter(whole)
    return all(vertex in rest for vertex in part)


def test_a_drive_is_built_from_rows_in_any_order_and_any_stored_time():
    def at(seconds, zone=UTC):
        return (BEGAN + timedelta(seconds=seconds)).astimezone(zone).isoformat()

    rows = [(at(i), 10 + i * STEP, -30.0) for i in range(100)]
    straight = build_track(rows)
    assert straight == build_track(reversed(rows))
    # A time without a zone is UTC, as everywhere in the index.
    assert straight == build_track([(t.replace("+00:00", ""), lat, lon) for t, lat, lon in rows])
    assert straight["distance_m"] == 1101
    # What has no readable time has no place in the order.
    assert build_track([*rows, (None, 50, 50), ("yesterday", 50, 50)]) == straight
    assert build_track([]) == {"distance_m": 0, "segments": []}


def test_a_day_of_fixes_becomes_a_line_a_browser_can_draw():
    rows = [
        (
            (BEGAN + timedelta(seconds=i)).isoformat(),
            10 + math.sin(i / 900) * 0.05,
            -30 + i * 2e-5 + math.cos(i / 300) * 0.01,
        )
        for i in range(20_000)
    ]
    drive = build_track(rows)
    assert sum(len(line) for line in drive["segments"]) == MAX_TRACK_VERTICES
    assert len(json.dumps(drive)) < 60_000
    # The distance is that of the whole drive, not of the thinned line.
    drawn = sum(distance_m(a, b) for line in drive["segments"] for a, b in itertools.pairwise(line))
    assert drawn == pytest.approx(drive["distance_m"], rel=0.01)


def test_limits_make_sense_together():
    assert MIN_ZOOM < MAX_ZOOM
    assert map_layers.TRACK_JITTER_M < map_layers.TRACK_MAX_HOP_M
