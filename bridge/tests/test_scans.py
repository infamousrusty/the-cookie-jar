"""What can be listened for, and the scans that hear it (``scans.py``).

A Biscuit runs one scan at a time, so what an operator ticks is turned into as
few scans as hear all of it. Subjects: that nothing asked for is left out; that
no scan is there for nothing; that what fills the list comes only when it was
asked for; and that every scan is one the command planner lets anybody run.
"""

from itertools import chain, combinations

import pytest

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
        # Neither fills the list with what was not asked for.
        ({"networks", "flock"}, ["scanap:", "flockwardrive:"]),
        ({"networks", "meta"}, ["scanap:", "sniffbt:type=meta"]),
        ({"bluetooth", "meta"}, ["sniffbt:type=all", "sniffbt:type=meta"]),
    ],
)
def test_what_can_be_heard_together_shares_a_scan(topics, expected):
    assert frames(topics) == expected


def _covered(scans, wanted: frozenset[str]) -> bool:
    return wanted <= {topic for scan in scans for topic in scan.hears}


def _fewest(wanted: frozenset[str]) -> int:
    """By trying them all: the fewest scans that hear it and bring nothing big unasked."""
    usable = [s for s in SCANS if wanted & set(s.hears) and wanted.issuperset(s.needs)]
    return next(
        n
        for n in range(1, len(wanted) + 1)
        if any(_covered(some, wanted) for some in combinations(usable, n))
    )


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
            # A scan of several brings what fills the list only if it was asked for.
            assert wanted.issuperset(scan.needs), (wanted, scan.key)


def test_no_shorter_way_to_hear_it_is_missed():
    for wanted in SMALL:
        assert len(turns(wanted)) == _fewest(wanted), wanted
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
def test_a_scan_is_a_plain_command_anybody_may_run(scan):
    p = planned(scan)
    assert p.bucket == "device"
    assert not p.is_attack
    assert not p.audit


def test_the_table_speaks_of_known_topics_only():
    assert len(TOPIC_IDS) == len(ALL)
    assert {topic.radio for topic in TOPICS} == {"wifi", "bluetooth", "both"}
    for scan in SCANS:
        assert scan.hears and set(scan.hears) <= TOPIC_IDS, scan
        assert set(scan.needs) <= set(scan.hears), scan
        # Without this it would be used for a part of what it brings.
        assert bool(scan.needs) == (len(scan.hears) > 1), scan
