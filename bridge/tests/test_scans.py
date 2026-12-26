"""What can be listened for, and the scans that hear it (``scans.py``).

A Biscuit runs one scan at a time, so what an operator ticks is turned into as
few scans as hear all of it. Subjects: that nothing asked for is left out; that
no scan is there for nothing; that of two ways as short the one is taken that
brings less besides; that a topic says so when more comes with it; and that every
scan is one the command planner lets anybody run.
"""

from itertools import chain, combinations

import pytest

from biscuit_bridge.catalogue import INDEX
from biscuit_bridge.commands import plan
from biscuit_bridge.scans import SCANS, TOPIC_IDS, TOPICS, Scan, turns

ALL = tuple(topic.id for topic in TOPICS)


def planned(scan: Scan):
    """The command as the planner takes it: attacks off, terms not accepted."""
    return plan({"command": "run", "key": scan.key, "args": scan.args})


def frames(topics) -> list[str]:
    return [planned(scan).ble_command.removeprefix("CMD:") for scan in turns(topics)]


# What is sent to the Biscuit when this one thing is asked for.
ALONE = {
    "networks": "scanap:",
    "clients": "scanall:",
    "beacons": "sniffbeacon:",
    "probes": "sniffprobe:",
    "disconnects": "sniffdeauth:",
    "pineapple": "sniffpinescan:",
    "pwnagotchi": "sniffpwn:",
    "frames": "packetcount:",
    "bluetooth": "sniffbt:type=all",
    "trackers": "sniffbt:type=findmy",
    "airtag": "sniffbt:type=airtag",
    "smarttag": "sniffbt:type=samsung",
    "flipper": "sniffbt:type=flipper",
    "skimmer": "sniffskim:",
    "axon": "sniffbt:type=axon",
    "meta": "sniffbt:type=meta",
    "meshtastic": "sniffbt:type=meshtastic",
    "ibeacon": "sniffbt:type=ibeacon",
    "nyanbox": "sniffbt:type=nyanbox",
    "biscuit": "sniffbt:type=biscuit",
    "flock": "flockwardrive:",
    "flocksig": "flocksig:require_oui=true,band=both,full_sweep=false",
}


def test_every_topic_can_be_heard_alone():
    assert {topic: frames([topic]) for topic in ALL} == {t: [f] for t, f in ALONE.items()}


@pytest.mark.parametrize(
    ("topics", "expected"),
    [
        ({"networks", "clients"}, ["scanall:"]),
        ({"networks", "bluetooth"}, ["wardriveall:"]),
        ({"networks", "bluetooth", "flock", "meta"}, ["wardriveall:"]),
        ({"networks", "clients", "bluetooth"}, ["scanall:", "sniffbt:type=all"]),
        ({"networks", "clients", "bluetooth", "flock"}, ["scanall:", "btflockwardrive:"]),
        ({"bluetooth", "flock"}, ["btflockwardrive:"]),
        ({"trackers", "airtag"}, ["sniffbt:type=findmy"]),
        # What looks for these lists everything as it is, so one scan will do.
        ({"flock", "meta"}, ["wardriveall:"]),
        ({"networks", "flock"}, ["wardriveall:"]),
        ({"bluetooth", "meta"}, ["wardriveall:"]),
        ({"networks", "clients", "flock"}, ["scanall:", "flockwardrive:"]),
    ],
)
def test_what_can_be_heard_together_shares_a_scan(topics, expected):
    assert frames(topics) == expected


def _covered(scans, wanted: frozenset[str]) -> bool:
    return wanted <= {topic for scan in scans for topic in scan.hears}


def _heard(scans) -> int:
    return sum(len(scan.hears) for scan in scans)


def _best(wanted: frozenset[str]) -> tuple[int, int]:
    """By trying them all: the fewest scans that hear it, and how little so many can hear."""
    usable = [s for s in SCANS if wanted & set(s.hears)]
    for n in range(1, len(wanted) + 1):
        if ways := [_heard(s) for s in combinations(usable, n) if _covered(s, wanted)]:
            return n, min(ways)
    raise AssertionError(wanted)


SMALL = [frozenset(some) for n in (1, 2, 3) for some in combinations(ALL, n)]
LARGE = [
    frozenset(ALL),
    *(frozenset(ALL) - {topic} for topic in ALL),
    *(frozenset(t.id for t in TOPICS if t.radio == radio) for radio in ("wifi", "bluetooth")),
    *(frozenset(ALL[i : i + 9]) for i in range(0, len(ALL) - 8, 3)),
]


def test_whatever_is_asked_for_is_heard_and_by_no_scan_too_many():
    for wanted in chain(SMALL, LARGE):
        scans = turns(wanted)
        assert _covered(scans, wanted), wanted
        assert len(scans) <= len(wanted), wanted
        for scan in scans:
            rest = [other for other in scans if other != scan]
            assert not _covered(rest, wanted), (wanted, scan.key)


def test_no_shorter_way_to_hear_it_is_missed_nor_one_that_brings_less_besides():
    for wanted in SMALL:
        scans = turns(wanted)
        assert (len(scans), _heard(scans)) == _best(wanted), wanted
    assert len(turns(ALL)) == 18


def test_neither_the_order_nor_a_repeat_changes_the_turns():
    for wanted in LARGE:
        some = sorted(wanted)
        assert turns(some) == turns(reversed(some)) == turns(some + some)


@pytest.mark.parametrize("topics", [[], ["everything"], ["networks", "attack"], [""], "networks"])
def test_no_topic_or_an_unknown_one_is_refused(topics):
    with pytest.raises(ValueError):
        turns(topics)


@pytest.mark.parametrize("scan", SCANS, ids=lambda scan: f"{scan.key} {scan.args}".strip())
def test_a_scan_needs_no_interlock_and_captures_nothing(scan):
    p = planned(scan)
    assert p.bucket == "device"
    assert not p.is_attack
    spec = INDEX[scan.key]
    assert not spec.capture
    # The wardriving scans transmit, so they are written to the audit log (ADR-0036).
    assert p.audit is spec.active


def test_the_table_speaks_of_known_topics_only():
    assert len(TOPIC_IDS) == len(ALL)
    assert {topic.radio for topic in TOPICS} == {"wifi", "bluetooth", "both"}
    for scan in SCANS:
        assert scan.hears and set(scan.hears) <= TOPIC_IDS, scan


def test_a_topic_says_so_when_its_scan_fills_the_list_with_more():
    said = {
        topic.id: next(
            (more for more in ("the networks", "every network") if more in topic.hint), ""
        )
        for topic in TOPICS
    }
    assert {id_: more for id_, more in said.items() if more} == {
        "clients": "the networks",
        **dict.fromkeys(("axon", "meta", "flock"), "every network"),
    }
