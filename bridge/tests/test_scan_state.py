"""What a Biscuit was last told to do, and whether it took it (``scan_state``)."""

import pytest

from biscuit_bridge.parser import RspFrame, parse_line
from biscuit_bridge.scan_state import ELSEWHERE, NOTHING_TOLD, REJECTED, ScanState
from biscuit_bridge.scans import TOPICS, looked_for, turns


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def scan(clock) -> ScanState:
    return ScanState(clock)


def seen(scan: ScanState) -> tuple[str, str, bool]:
    return scan.key, scan.kind, scan.known


def test_what_somebody_last_wanted_outlives_the_link(scan):
    assert scan.told == NOTHING_TOLD
    start(scan, "sniffbt", "sniffbt:type=flipper", "flipper")
    assert scan.told == "sniffbt type=flipper"
    start(scan, "idle", "stopscan")
    scan.lost()
    assert (scan.told, scan.known) == ("idle", False)
    start(scan)
    assert say(scan, "RSP:scanap:ERROR:busy") is True
    assert scan.told == REJECTED
    scan.lost()
    assert scan.told == REJECTED
    start(scan)
    assert scan.told == "scan_ap"


def test_what_did_not_come_from_the_app_is_told_apart_from_the_same_scan_of_its_own(scan):
    scan.asked(by_app=True)
    start(scan)
    assert scan.told == "scan_ap"
    scan.asked(by_app=False)
    assert scan.told == ELSEWHERE  # already, since it may never be delivered
    start(scan)
    assert (scan.told, *seen(scan)) == (ELSEWHERE, "scan_ap", "", True)
    assert say(scan, "RSP:scanap:ERROR:busy") is True
    assert scan.told == ELSEWHERE
    scan.lost()
    assert scan.told == ELSEWHERE
    scan.asked(by_app=True)
    assert scan.told == ELSEWHERE  # until the app's own has gone out
    start(scan)
    assert scan.told == "scan_ap"


def test_a_command_from_elsewhere_during_a_write_of_the_app_is_the_later_one(scan):
    scan.asked(by_app=True)
    scan.writing("CMD:scanap")
    scan.asked(by_app=False)
    scan.written("scan_ap")
    assert scan.told == ELSEWHERE


def say(scan: ScanState, line: str) -> bool:
    answer = parse_line(line)
    assert isinstance(answer, RspFrame)
    return scan.rejected(answer)


def start(scan: ScanState, key: str = "scan_ap", command: str = "scanap", kind: str = "") -> None:
    scan.writing(f"CMD:{command}")
    scan.written(key, kind)


def test_nothing_is_known_until_it_has_been_told_something_over_this_link(scan):
    assert seen(scan) == ("idle", "", False)
    start(scan, "sniffbt", "sniffbt:type=flipper", "flipper")
    assert seen(scan) == ("sniffbt", "flipper", True)
    scan.lost()
    assert seen(scan) == ("idle", "", False)
    start(scan, "idle", "stopscan")
    assert seen(scan) == ("idle", "", True)


@pytest.mark.parametrize(
    "answer",
    ["RSP:scanap:ERROR", "RSP:scanap:ERROR:wifi_busy", "RSP:SCANAP:ERROR,busy"],
)
def test_a_command_that_it_rejects_leaves_nothing_known(scan, answer):
    start(scan)
    assert say(scan, answer) is True
    assert seen(scan) == ("idle", "", False)


def test_an_answer_can_come_before_the_write_is_over(scan):
    scan.writing("CMD:scanap")
    assert say(scan, "RSP:scanap:ERROR:wifi_busy") is True
    scan.written("scan_ap")
    assert seen(scan) == ("idle", "", False)
    assert scan.told == REJECTED
    start(scan)  # and it does not stick to the next one
    assert seen(scan) == ("scan_ap", "", True)


@pytest.mark.parametrize(
    "answer", ["RSP:scanap:OK", "RSP:scansta:ERROR:busy", "RSP:stopscan:OK", "RSP:time:ERROR"]
)
def test_other_answers_change_nothing(scan, answer):
    start(scan)
    assert say(scan, answer) is False
    assert seen(scan) == ("scan_ap", "", True)


def test_a_device_found_belongs_to_the_scan_that_looked_for_it(scan, clock):
    start(scan, "sniffbt", "sniffbt:type=airtag", "airtag")
    assert scan.looked_for("BLE") == ""  # nothing is known of what it did before
    clock.now += 2
    assert scan.looked_for("BLE") == "airtag"
    start(scan, "sniffbt", "sniffbt:type=flipper", "flipper")
    assert scan.looked_for("BLE") == ""  # it can still be an AirTag
    clock.now += 2
    assert scan.looked_for("BLE") == "flipper"
    start(scan, "sniffbt_all", "sniffbt:type=all")
    clock.now += 2
    assert scan.looked_for("BLE") == ""


def test_after_a_stop_there_is_nothing_left_of_the_scan_before(scan, clock):
    start(scan, "scan_ap", "scanap")
    start(scan, "idle", "stopscan")
    start(scan, "sniffbt", "sniffbt:type=airtag", "airtag")
    assert scan.looked_for("BLE") == "airtag"
    assert say(scan, "RSP:sniffbt:ERROR") is True
    assert scan.looked_for("BLE") == ""


def test_what_reports_its_finds_as_any_device_says_what_it_looks_for():
    """The others say it in the record, and a general scan looks for nothing in particular."""
    named = {}
    for topic in TOPICS:
        [scan] = turns([topic.id])
        kind = scan.args.partition("=")[2]
        if found := looked_for(scan.key, kind, scan.device_type or "BLE"):
            named[topic.id] = found
    assert named and all(topic == found for topic, found in named.items())
    assert set(named) == {"airtag", "flipper", "skimmer", "axon", "meshtastic", "smarttag"}
    assert looked_for("idle", "", "BLE") == looked_for("no such key", "airtag", "BLE") == ""


def test_a_search_that_reports_every_device_names_only_what_it_was_for():
    """The one for Axon cameras: on a board with one radio chip it is the scan of everything."""
    found = {of: looked_for("sniffbt", "axon", of) for of in ("AXON", "BLE", "CLASSIC", "")}
    assert found == {"AXON": "axon", "BLE": "", "CLASSIC": "", "": ""}
    # And one of those that another scan reports was not found by a search.
    assert looked_for("wardriveall", "", "AXON") == looked_for("sniffbt_all", "", "AXON") == ""
