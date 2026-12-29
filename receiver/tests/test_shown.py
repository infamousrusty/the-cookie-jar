"""What live senders heard last, for the page that shows it while it arrives."""

from __future__ import annotations

from itertools import pairwise

import pytest

from wardrive_receiver.map_layers import distance_m
from wardrive_receiver.service import shown
from wardrive_receiver.service.shown import (
    MAX_ITEMS,
    MAX_PLACES,
    SHOWN_SECONDS,
    About,
    Shown,
)

NODE = "a" * 16


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def what(clock):
    return Shown(clock)


def _wifi(number=1, **more):
    return {"t": "wifi", "mac": f"02:00:00:00:{number // 256:02X}:{number % 256:02X}"} | more


def _at(lat, lon, ts=0.0, **more):
    return {"lat": lat, "lon": lon, "acc": 5, "ts": int(ts * 1000)} | more


def test_a_page_gets_only_what_is_new_since_it_asked(what):
    what.add(NODE, "Van", _wifi(1), About())
    what.add(NODE, "Van", _wifi(2), About())
    first = what.since()
    assert [one["id"][-2:] for one in first["items"]] == ["02", "01"]
    assert what.since(first["run"], first["number"])["items"] == []
    what.add(NODE, "Van", _wifi(1, rssi=-50), About())
    after = what.since(first["run"], first["number"])
    assert [(one["id"][-2:], one["seen"]) for one in after["items"]] == [("01", 2)]
    # The numbers of another run say nothing about this one.
    assert len(what.since("0" * 16, after["number"])["items"]) == 2


def test_a_page_opened_late_gets_everything_in_steps(what):
    for number in range(2 * MAX_ITEMS + 5):
        what.add(NODE, "Van", _wifi(number), About())
    run, number, got, answers = "", 0, [], 0
    while True:
        answer = what.since(run, number)
        run, number, answers = answer["run"], answer["number"], answers + 1
        got += answer["items"]
        if not answer["more"]:
            break
        # Something arrives between two of them.
        what.add(NODE, "Van", _wifi(3), About())
    assert answers == 3
    assert len({one["ref"] for one in got}) == 2 * MAX_ITEMS + 5


def test_only_so_many_and_only_for_so_long(what, clock, monkeypatch):
    monkeypatch.setattr(shown, "MAX_SHOWN", 3)
    for number in range(5):
        what.add(NODE, "Van", _wifi(number), About())
    assert [one["id"][-2:] for one in what.since()["items"]] == ["04", "03", "02"]
    what.moved(NODE, _at(54.0, -31.0))
    clock.now += SHOWN_SECONDS - 1
    what.add(NODE, "Van", _wifi(9), About())
    clock.now += 2
    left = what.since()
    assert ([one["id"][-2:] for one in left["items"]], left["ways"]) == (["09"], [])


def test_a_device_is_drawn_where_it_was_heard_best(what):
    def place():
        (one,) = what.since()["items"]
        return one["latitude"], one["longitude"]

    what.add(NODE, "Van", _wifi(rssi=-60), About())
    assert place() == (None, None)
    what.add(NODE, "Van", _wifi(rssi=-80, **_at(54.1, -31.1)), About())
    assert place() == (54.1, -31.1)
    what.add(NODE, "Van", _wifi(rssi=-90, **_at(54.2, -31.2)), About())
    assert place() == (54.1, -31.1)
    what.add(NODE, "Van", _wifi(rssi=-50, **_at(54.3, -31.3)), About())
    assert place() == (54.3, -31.3)
    what.add(NODE, "Van", _wifi(rssi=-40, **_at(0.0, 0.0)), About())
    assert place() == (54.3, -31.3)


@pytest.mark.parametrize("name", ["Example_nomap", "Example_OPTOUT_x"])
def test_a_network_that_asks_not_to_be_mapped_has_no_place(what, name):
    what.add(NODE, "Van", _wifi(rssi=-60, **_at(54.1, -31.1)), About())
    what.add(
        NODE, "Van", _wifi(rssi=-70, ssid_hex=name.encode().hex(), **_at(54.1, -31.1)), About()
    )
    (one,) = what.since()["items"]
    assert (one["name"], one["latitude"], one["longitude"]) == (name, None, None)
    # Also when it is heard again without its name.
    what.add(NODE, "Van", _wifi(rssi=-20, **_at(54.1, -31.1)), About())
    (one,) = what.since()["items"]
    assert one["latitude"] is None


def test_an_aircraft_is_where_it_says_it_is(what):
    line = {"t": "aircraft", "id": "400001", "at_lat": 55.0, "at_lon": -30.0}
    what.add(NODE, "Roof", line | _at(54.0, -31.0), About())
    (one,) = what.since()["items"]
    assert (one["latitude"], one["longitude"], one["radio"]) == (55.0, -30.0, "ADS_B")
    what.add(NODE, "Roof", {"t": "aircraft", "id": "400001"} | _at(54.0, -31.0), About())
    (one,) = what.since()["items"]
    assert (one["latitude"], one["longitude"]) == (55.0, -30.0)


def _way(what):
    (way,) = what.since()["ways"]
    return way


def test_the_line_of_a_sender_leaves_out_what_is_no_way(what):
    for ts, lat in ((0, 54.0), (5, 54.00005), (10, 54.001), (20, 54.002)):
        what.moved(NODE, _at(lat, -31.0, ts))
    assert [len(piece) for piece in _way(what)["segments"]] == [3]
    # Half an hour of silence, and a jump that nobody drives.
    what.moved(NODE, _at(54.003, -31.0, 4000))
    what.moved(NODE, _at(54.043, -31.0, 4001))
    assert [len(piece) for piece in _way(what)["segments"]] == [3, 1, 1]
    # What comes late after a lost link is not drawn backwards.
    what.moved(NODE, _at(54.001, -31.0, 30))
    assert _way(what)["latitude"] == 54.043
    what.moved(NODE, _at(0.0, 0.0, 5000))
    assert _way(what)["latitude"] == 54.043


def test_a_long_way_keeps_its_shape_with_fewer_places(what):
    for step in range(5 * MAX_PLACES):
        what.moved(NODE, _at(round(54.0 + step * 0.0003, 5), -31.0, step * 3))
    way = _way(what)
    (piece,) = way["segments"]
    here = (way["latitude"], way["longitude"])
    assert MAX_PLACES // 4 < len(piece) <= MAX_PLACES
    assert (piece[0], here) == (
        (54.0, -31.0),
        (round(54.0 + (5 * MAX_PLACES - 1) * 0.0003, 5), -31.0),
    )
    assert max(distance_m(a, b) for a, b in pairwise([*piece, here])) < 500


def test_a_way_is_sent_when_it_got_longer(what):
    what.moved(NODE, _at(54.0, -31.0))
    first = what.since()
    what.moved(NODE, _at(54.0, -31.0, 5))
    assert what.since(first["run"], first["number"])["ways"] == []
    what.moved(NODE, _at(54.001, -31.0, 10))
    assert len(what.since(first["run"], first["number"])["ways"]) == 1


def test_what_somebody_deleted_is_gone_from_open_pages_too(what):
    other = "b" * 16
    for node in (NODE, other):
        what.add(node, "Van", _wifi(), About())
        what.moved(node, _at(54.0, -31.0))
    before = what.since()
    what.forget(NODE)
    after = what.since(before["run"], before["number"])
    assert after["run"] != before["run"]
    assert [one["source_id"] for one in after["items"] + after["ways"]] == [other, other]
