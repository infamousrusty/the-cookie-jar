"""What a Biscuit has heard lately (``heard.py``, ADR-0028).

One entry for each device, in memory, for a limited time and up to a limited
number. Subjects: what an entry says; how reports of one device add up; that
two devices are never taken for one, whatever they are shown as; the networks a
client asks for; what a scan was looking for; frames that disconnect; the
limits, and that a flood of one kind does not push out another; that an address
is not kept; and that names from other people's radios
arrive as short printable text.
"""

import json
import threading

import pytest

from biscuit_bridge.heard import (
    KEEP_SECONDS,
    MANY_DISCONNECTS,
    MAX_DISCONNECTS,
    MAX_ENTRIES,
    MAX_FOUND,
    MAX_SEARCHED,
    HeardTable,
)
from biscuit_bridge.parser import (
    DETECTIONS,
    APObservation,
    BTObservation,
    Detection,
    DisconnectObservation,
    FrameCounts,
    ProbeObservation,
    STAObservation,
    parse_line,
)

PHONE = "02:00:00:00:00:01"
OTHER = "02:00:00:00:00:02"
HOME = "02:00:00:00:00:03"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def table(clock) -> HeardTable:
    return HeardTable(clock=clock)


def bt(mac=PHONE, rssi=-60, name="", dev_type="BLE") -> BTObservation:
    return BTObservation(mac=mac, rssi=rssi, dev_type=dev_type, name=name)


def ap(bssid=PHONE, ssid="Net", channel=6, rssi=-50, security="[WPA2_PSK]") -> APObservation:
    return APObservation(ssid=ssid, bssid=bssid, channel=channel, rssi=rssi, security=security)


def probe(ssid="", mac=PHONE, **fields) -> ProbeObservation:
    return ProbeObservation(mac=mac, ssid=ssid, **fields)


def found(what="flock", mac=PHONE, name="", detail="", **fields) -> Detection:
    return Detection(what=what, mac=mac, rssi=-60, name=name, detail=detail, **fields)


def items(table: HeardTable, limit: int = 1000) -> list[dict]:
    return table.snapshot(limit)["items"]


def test_an_access_point_says_what_was_reported(table, clock):
    table.access_point(ap(channel=36))
    clock.now += 2.5
    [item] = items(table)
    ref = item.pop("ref")
    assert len(ref) == 16 and PHONE.replace(":", "").lower() not in ref
    assert item == {
        "kind": "ap",
        "what": "",
        "id": PHONE,
        "name": "Net",
        "detail": "[WPA2_PSK]",
        "channel": 36,
        "band": "5GHz",
        "network": "",
        "asks": [],
        "found_by": "",
        "burst": 0,
        "burst_age": None,
        "rssi": -50,
        "best": -50,
        "seen": 1,
        "first_age": 2.5,
        "last_age": 2.5,
    }


def test_reports_of_one_device_add_up_in_one_entry(table, clock):
    table.bluetooth(bt(rssi=-70, name="Speaker"), "id-1")
    clock.now += 10
    table.bluetooth(bt(rssi=-55), "id-1")  # no name this time
    clock.now += 10
    table.bluetooth(bt(rssi=-80), "id-1")
    clock.now += 1
    [item] = items(table)
    assert item["name"] == "Speaker"
    assert (item["rssi"], item["best"], item["seen"]) == (-80, -55, 3)
    assert (item["first_age"], item["last_age"]) == (21.0, 1.0)


def test_a_new_name_channel_or_type_replaces_the_old_one(table):
    table.access_point(ap(ssid="Old", channel=1, security="[OPEN]"))
    table.access_point(ap(ssid="New", channel=11, security="[WPA3]"))
    [item] = items(table)
    assert (item["name"], item["channel"], item["detail"]) == ("New", 11, "[WPA3]")


def test_pwnagotchis_share_an_address_and_are_told_apart_by_name(table):
    for name, captures in (("Rex", "3"), ("Mina", "9"), ("Rex", "4")):
        table.detection(found("pwnagotchi", name=name, detail=captures), "shown")
    assert [(i["name"], i["detail"], i["seen"]) for i in items(table)] == [
        ("Rex", "4", 2),
        ("Mina", "9", 1),
    ]


def test_two_devices_shown_alike_stay_two(table):
    """With MAC addresses cut to the vendor, many devices share what is shown."""
    table.bluetooth(bt(PHONE), "02:00:00")
    table.bluetooth(bt(OTHER), "02:00:00")
    assert [i["id"] for i in items(table)] == ["02:00:00", "02:00:00"]
    assert len({i["ref"] for i in items(table)}) == 2


def test_one_address_heard_as_two_kinds_is_two_entries(table):
    table.access_point(ap(PHONE))
    table.station(STAObservation(mac=PHONE, rssi=-40), "shown")
    assert {i["kind"] for i in items(table)} == {"ap", "sta"}


def test_a_station_without_an_address_is_left_out(table):
    table.station(STAObservation(mac=None, rssi=-40), "")
    assert len(table) == 0


def test_a_station_is_listed_with_its_network_and_channel(table):
    table.station(STAObservation(mac=PHONE, bssid=OTHER, channel=36, rssi=2), "shown")
    [item] = items(table)
    assert (item["network"], item["channel"], item["band"]) == (OTHER, 36, "5GHz")
    assert (item["rssi"], item["best"]) == (2, 2)
    # A record that leaves them out does not take them away; a new one replaces them.
    table.station(STAObservation(mac=PHONE, rssi=-50), "shown")
    [item] = items(table)
    assert (item["network"], item["channel"], item["band"]) == (OTHER, 36, "5GHz")
    table.station(STAObservation(mac=PHONE, bssid=HOME, channel=6), "shown")
    [item] = items(table)
    assert (item["network"], item["channel"], item["band"]) == (HOME, 6, "2.4GHz")


def test_a_station_without_a_signal_keeps_the_last_one_it_had(table):
    table.station(STAObservation(mac=PHONE), "s")
    assert (items(table)[0]["rssi"], items(table)[0]["best"]) == (None, None)
    table.station(STAObservation(mac=PHONE, rssi=-44), "s")
    table.station(STAObservation(mac=PHONE), "s")
    assert (items(table)[0]["rssi"], items(table)[0]["best"]) == (-44, -44)


def test_a_client_that_asks_for_networks_says_which_newest_first(table):
    table.station(STAObservation(mac=PHONE, bssid=HOME, channel=6, rssi=-50), "s")
    for ssid in ("One", "Two", "", "Three", "Four", "Two", "Two"):
        table.probe(probe(ssid, channel=11, rssi=-70), "s")
    [item] = items(table)  # the client's own entry
    assert item["asks"] == ["Two", "Four", "Three"]
    assert (item["kind"], item["what"], item["name"], item["network"]) == ("sta", "", "", HOME)
    assert item["detail"] == "asked"
    assert (item["channel"], item["rssi"], item["best"], item["seen"]) == (11, -70, -50, 8)


def test_a_client_that_asks_for_any_network_names_none(table):
    table.probe(probe(""), "s")
    [item] = items(table)
    assert (item["kind"], item["asks"], item["rssi"], item["channel"]) == ("sta", [], None, None)
    assert item["detail"] == "asked"  # which is not the same as having asked for nothing


def test_a_name_asked_for_goes_after_its_own_time(table, clock):
    """However long the client itself stays in the list."""
    table.probe(probe("Hotel"), "s")
    clock.now += KEEP_SECONDS / 2
    table.probe(probe("Home"), "s")
    clock.now += KEEP_SECONDS / 2 - 1
    assert items(table)[0]["asks"] == ["Home", "Hotel"]
    table.probe(probe("Home"), "s")
    clock.now += 1
    assert items(table)[0]["asks"] == ["Home"]
    table.station(STAObservation(mac=PHONE, rssi=-40), "s")
    clock.now += KEEP_SECONDS - 1
    table.station(STAObservation(mac=PHONE, rssi=-40), "s")
    clock.now += 1
    table.expire()
    [entry] = table._entries.values()
    assert (entry.asks, entry.seen) == ((), 5)  # not only hidden


def test_a_network_asked_for_is_kept_as_short_printable_text(table):
    table.probe(probe("a\x1b\u202e" + "é" * 100), "s")
    assert items(table)[0]["asks"] == ["a" + "é" * 31]


@pytest.mark.parametrize("what", DETECTIONS)
def test_what_a_scan_was_looking_for_says_what_it_is(table, what):
    table.detection(found(what, name="Name", detail="mark", channel=36), "shown")
    [item] = items(table)
    assert (item["kind"], item["what"], item["id"]) == ("find", what, "shown")
    assert (item["name"], item["detail"]) == ("Name", "mark")
    assert (item["channel"], item["band"], item["rssi"]) == (36, "5GHz", -60)


def test_a_bluetooth_device_says_which_scan_it_was_found_for(table):
    """Some scans report what they find as any Bluetooth device."""
    table.bluetooth(bt(), "s", looked_for="airtag")
    [item] = items(table)
    assert (item["kind"], item["what"], item["found_by"]) == ("bt", "", "airtag")
    table.bluetooth(bt(), "s")  # heard again by a scan for all of them
    assert (items(table)[0]["found_by"], items(table)[0]["seen"]) == ("airtag", 2)
    table.bluetooth(bt(), "s", looked_for="flipper")
    assert items(table)[0]["found_by"] == "flipper"


def test_one_address_found_as_two_things_is_two_entries(table):
    table.access_point(ap(PHONE))
    table.detection(found("pineapple"), PHONE)
    table.detection(found("flock"), "shown")
    table.detection(found("flock"), "shown")
    assert [(i["what"], i["seen"]) for i in items(table)] == [
        ("flock", 2),
        ("pineapple", 1),
        ("", 1),
    ]


def disconnect(source=HOME, bssid=HOME, to_all=True, frame="deauth") -> DisconnectObservation:
    return DisconnectObservation(source, bssid, frame, to_all, channel=6, rssi=-60)


def test_disconnects_are_told_apart_by_sender_network_and_whom_they_are_for(table):
    for one in (
        disconnect(),
        disconnect(to_all=False),
        disconnect(bssid=OTHER),
        disconnect(source=OTHER),
        disconnect(frame="disassoc"),  # the first one's again, by the other kind of frame
    ):
        table.disconnect(one, one.source)
    listed = [(i["id"], i["network"], i["detail"], i["seen"]) for i in items(table)]
    assert listed == [
        (HOME, HOME, "disassoc all", 2),
        (OTHER, HOME, "deauth all", 1),
        (HOME, OTHER, "deauth all", 1),
        (HOME, HOME, "deauth one", 1),
    ]
    assert {(i["kind"], i["what"], i["channel"]) for i in items(table)} == {
        ("find", "disconnect", 6)
    }


def _burst(table: HeardTable, sender: str) -> tuple[int, float | None]:
    """The most of them at once by this sender, and how long ago that was."""
    return max((i["burst"], i["burst_age"]) for i in items(table) if i["id"] == sender)


def _disconnects(table: HeardTable, clock: Clock, many: int) -> None:
    for _ in range(many):
        table.disconnect(disconnect(), HOME)
        clock.now += 1


def test_a_few_disconnects_now_and_then_are_not_called_many(table, clock):
    """They are what a network sends, however long the list is kept."""
    for _ in range(12):
        table.disconnect(disconnect(), HOME)
        clock.now += 30
    [item] = items(table)
    assert (item["seen"], item["burst"], item["burst_age"]) == (12, 0, None)
    clock.now += 60
    _disconnects(table, clock, MANY_DISCONNECTS)
    assert _burst(table, HOME) == (0, None)
    _disconnects(table, clock, 1)
    assert _burst(table, HOME) == (MANY_DISCONNECTS + 1, 1.0)


def test_many_disconnects_at_once_are_counted_by_who_sent_them(table, clock):
    for i in range(20):  # to one device after another, and from another sender in between
        table.disconnect(disconnect(to_all=False, bssid=(HOME, PHONE)[i % 2]), HOME)
        table.disconnect(disconnect(source=OTHER), OTHER)
        clock.now += 1
    assert _burst(table, HOME) == _burst(table, OTHER) == (20, 1.0)


def test_when_many_disconnects_came_is_said_until_it_is_too_long_ago(table, clock):
    _disconnects(table, clock, 20)
    clock.now += 600
    table.disconnect(disconnect(), HOME)
    assert _burst(table, HOME) == (20, 601.0)  # it did happen, but not just now
    clock.now += 60
    _disconnects(table, clock, MANY_DISCONNECTS + 2)
    assert _burst(table, HOME) == (MANY_DISCONNECTS + 2, 1.0)  # the last time, not the worst
    while clock.now < 1000 + 2 * KEEP_SECONDS + 700:
        clock.now += 300
        table.disconnect(disconnect(), HOME)  # the entry itself stays
    [item] = items(table)
    assert (item["burst"], item["burst_age"]) == (0, None)


def test_who_sent_a_disconnect_is_not_remembered_longer_than_that(table, clock):
    table.disconnect(disconnect(source=PHONE), "shown-id")
    assert PHONE not in repr(table._disconnects)
    clock.now += 60
    table.expire()
    assert not table._disconnects
    table.disconnect(disconnect(source=PHONE), "shown-id")
    table.clear()
    assert not table._disconnects


def test_whom_a_disconnect_was_addressed_to_is_not_kept(table):
    for to in (PHONE, OTHER):
        obs = parse_line(f"DATA:DEAUTH:{HOME},{to},{HOME},6,-60,deauth")
        table.disconnect(obs, obs.source)
    [item] = items(table)  # nor to be told from how many entries there are
    assert item["seen"] == 2
    kept = repr(table._entries) + json.dumps(table.snapshot(10))
    assert PHONE not in kept and OTHER not in kept


def counts(beacons: int) -> FrameCounts:
    return FrameCounts(beacons, 2, 3, 4, 5, weakest=-90, strongest=-30)


def test_frame_counts_replace_one_another(table, clock):
    assert table.snapshot(10)["frames"] is None
    table.count_frames(counts(100))
    clock.now += 5
    table.count_frames(counts(7))  # a new scan counts from the start
    clock.now += 1.5
    snapshot = table.snapshot(10)
    assert snapshot["frames"] == {
        "beacons": 7,
        "probes": 2,
        "deauths": 3,
        "data": 4,
        "eapol": 5,
        "weakest": -90,
        "strongest": -30,
        "age": 1.5,
    }
    assert (snapshot["items"], snapshot["total"]) == ([], 0)  # they are no device


def test_frame_counts_are_forgotten_after_their_time_and_by_clear(table, clock):
    table.count_frames(counts(1))
    table.bluetooth(bt(), "id-1")
    clock.now += KEEP_SECONDS - 1
    assert table.snapshot(10)["frames"]["beacons"] == 1
    table.bluetooth(bt(), "id-1")  # devices still heard do not keep them
    clock.now += 1
    table.expire()
    assert table._frames is None
    assert table.snapshot(10)["frames"] is None
    table.count_frames(counts(1))
    table.clear()
    assert table.snapshot(10)["frames"] is None


def test_the_address_is_not_kept_when_another_id_is_shown(table):
    table.bluetooth(bt(name="Phone"), "shown-id")
    table.probe(probe("Net"), "shown-id")
    table.detection(found(), "shown-id")
    table.disconnect(disconnect(source=PHONE), "shown-id")
    assert len(table) == 4
    assert PHONE not in repr(table._entries)
    assert PHONE not in json.dumps(table.snapshot(10))


def test_the_reference_to_a_device_means_nothing_in_another_table(table, clock):
    second = HeardTable(clock=clock)
    table.bluetooth(bt(), "x")
    second.bluetooth(bt(), "x")
    assert items(table)[0]["ref"] != items(second)[0]["ref"]


def test_a_device_is_forgotten_after_it_was_last_heard(table, clock):
    table.bluetooth(bt(PHONE), "a")
    clock.now += KEEP_SECONDS / 2
    table.bluetooth(bt(OTHER), "b")
    clock.now += KEEP_SECONDS / 2
    assert [i["id"] for i in items(table)] == ["b"]
    clock.now += KEEP_SECONDS / 2
    assert len(table) == 0
    assert not table._entries  # not only hidden


def test_a_device_heard_again_after_its_time_is_a_new_one(table, clock):
    """With nobody reading in between: the old name and signal do not come back."""
    table.bluetooth(bt(rssi=-30, name="Old"), "id-1")
    clock.now += KEEP_SECONDS
    table.bluetooth(bt(rssi=-80), "id-1")
    [item] = items(table)
    assert (item["name"], item["best"], item["seen"], item["first_age"]) == ("", -80, 1, 0)


def test_what_is_too_old_can_be_forgotten_with_nobody_reading(table, clock):
    table.bluetooth(bt(PHONE), "id-1")
    clock.now += 60
    table.bluetooth(bt(OTHER), "id-2")
    clock.now += KEEP_SECONDS - 60
    table.expire()
    assert [e.shown_id for e in table._entries.values()] == ["id-2"]
    clock.now += 60
    table.expire()
    assert not table._entries


def test_a_table_that_is_no_longer_full_does_not_say_it_is(clock):
    table = HeardTable(max_entries=2, clock=clock)
    for i in range(5):
        table.bluetooth(bt(f"02:00:00:00:00:{i:02X}"), f"id-{i}")
    assert table.snapshot(10)["full"] == ["devices"]
    clock.now += KEEP_SECONDS
    table.bluetooth(bt(PHONE), "id-1")
    assert (table.snapshot(10)["total"], table.snapshot(10)["full"]) == (1, [])


def test_a_device_heard_again_is_kept(table, clock):
    table.bluetooth(bt(PHONE), "a")
    table.bluetooth(bt(OTHER), "b")
    clock.now += KEEP_SECONDS - 1
    table.bluetooth(bt(PHONE), "a")
    clock.now += 2
    assert [i["id"] for i in items(table)] == ["a"]


def test_a_full_table_drops_what_was_heard_longest_ago(clock):
    table = HeardTable(max_entries=2, clock=clock)
    table.bluetooth(bt("02:00:00:00:00:0A"), "a")
    table.bluetooth(bt("02:00:00:00:00:0B"), "b")
    table.bluetooth(bt("02:00:00:00:00:0A"), "a")
    table.bluetooth(bt("02:00:00:00:00:0C"), "c")
    snapshot = table.snapshot(10)
    assert [i["id"] for i in snapshot["items"]] == ["c", "a"]
    assert (snapshot["total"], snapshot["full"]) == (2, ["devices"])
    with pytest.raises(ValueError):
        HeardTable(max_entries=0)


def test_a_flood_of_new_devices_stays_within_the_limit(table):
    for i in range(MAX_ENTRIES * 3):
        table.bluetooth(bt(f"02:00:00:00:{i >> 8:02X}:{i & 255:02X}"), str(i))
    assert len(table) == MAX_ENTRIES
    assert table.snapshot(10)["full"] == ["devices"]


def _flood(count: int, report) -> None:
    for i in range(count):
        report(f"02:00:00:01:{i >> 8:02X}:{i & 255:02X}")


def test_what_was_found_is_not_pushed_out_by_a_flood_of_devices(table):
    """A phone that changes its address with each probe is enough for one."""
    table.detection(found("flock"), "camera")
    table.disconnect(disconnect(), "sender")
    table.bluetooth(bt(PHONE), "tag", looked_for="airtag")
    table.bluetooth(bt(OTHER), "phone")
    _flood(MAX_ENTRIES + 7, lambda mac: table.probe(probe("Net", mac), "s"))
    snapshot = table.snapshot(300)
    assert [i["id"] for i in snapshot["items"]][-3:] == ["tag", "sender", "camera"]
    assert (len(snapshot["items"]), snapshot["full"]) == (300, ["devices"])
    assert [i["id"] for i in table.snapshot(2)["items"]] == ["tag", "sender"]


def test_a_flood_of_finds_or_disconnects_stays_in_its_own_place(table):
    table.bluetooth(bt(OTHER), "phone")
    table.detection(found("flock"), "camera")
    _flood(MAX_DISCONNECTS + 5, lambda mac: table.disconnect(disconnect(source=mac), "sender"))
    assert len(table) == MAX_DISCONNECTS + 2
    _flood(MAX_FOUND + 5, lambda mac: table.detection(found("meta", mac), "glasses"))
    snapshot = table.snapshot(1000)
    assert snapshot["total"] == MAX_FOUND + MAX_DISCONNECTS + 1
    assert snapshot["full"] == ["found", "disconnects"]
    assert snapshot["items"][-1]["id"] == "phone"


def test_what_a_scan_looked_for_does_not_push_out_what_was_found(table):
    """Firmware that does not know a kind of device reports every device for it."""
    table.detection(found("flock"), "camera")
    _flood(MAX_SEARCHED + 5, lambda mac: table.bluetooth(bt(mac), "tag", looked_for="airtag"))
    snapshot = table.snapshot(1000)
    assert (snapshot["total"], snapshot["full"]) == (MAX_SEARCHED + 1, ["searched"])
    assert snapshot["items"][-1]["id"] == "camera"


def test_a_device_heard_before_it_was_looked_for_moves_to_that_place(table):
    table.bluetooth(bt(PHONE), "tag")
    table.bluetooth(bt(PHONE), "tag", looked_for="airtag")
    table.bluetooth(bt(PHONE), "tag")
    _flood(MAX_ENTRIES + 1, lambda mac: table.bluetooth(bt(mac), "s"))
    assert items(table)[-1]["id"] == "tag"
    # There it makes room like any other.
    _flood(MAX_SEARCHED, lambda mac: table.bluetooth(bt(mac), "s", looked_for="airtag"))
    assert "tag" not in {item["id"] for item in items(table)}


def test_a_snapshot_is_the_most_recent_part_and_says_how_much_there_is(table):
    for i in range(5):
        table.bluetooth(bt(f"02:00:00:00:00:{i:02X}"), str(i))
    snapshot = table.snapshot(2)
    assert [i["id"] for i in snapshot["items"]] == ["4", "3"]
    assert snapshot["total"] == 5
    assert snapshot["keep_seconds"] == int(KEEP_SECONDS)
    assert table.snapshot(0)["items"] == [] == table.snapshot(-1)["items"]


def test_clearing_forgets_everything(clock):
    table = HeardTable(max_entries=1, clock=clock)
    table.bluetooth(bt(PHONE), "a")
    table.bluetooth(bt(OTHER), "b")
    table.clear()
    assert table.snapshot(10)["items"] == []
    assert table.snapshot(10)["full"] == []


@pytest.mark.parametrize(
    ("said", "kept"),
    [
        ("plain", "plain"),
        ("a\x1b[31mb\x00\n", "a[31mb"),
        ("\u202egnp.exe", "gnp.exe"),  # a right-to-left override
        ("\ud800lone", "lone"),  # half of a character: not valid text
        ("  spaced  ", "spaced"),
        ("é" * 200, "é" * 64),
        ("\u200b\u200b", ""),
    ],
)
def test_a_name_is_kept_as_short_printable_text(table, said, kept):
    table.bluetooth(bt(name=said, dev_type=said), "x")
    [item] = items(table)
    assert item["name"] == kept
    assert item["detail"] == kept
    json.dumps(item, ensure_ascii=False).encode("utf-8")


LONG = "\U0001f36a" * 100  # four bytes a character
SHOWN = "f" * 64


def _long_client(table: HeardTable, mac: str) -> None:
    table.station(STAObservation(mac=mac, bssid=mac, channel=149, rssi=-100), SHOWN)
    for i in range(9):
        table.probe(probe(str(i) + LONG, mac, channel=149, rssi=-100), SHOWN)


@pytest.mark.parametrize(
    "report",
    [
        lambda t, mac: t.bluetooth(bt(mac, -100, LONG, LONG), SHOWN, looked_for="meshtastic"),
        lambda t, mac: t.access_point(ap(mac, LONG, 149, -100, LONG)),
        _long_client,
        lambda t, mac: t.detection(found("pwnagotchi", mac, LONG, LONG, channel=149), SHOWN),
        lambda t, mac: t.disconnect(disconnect(mac, mac, frame="disassoc"), SHOWN),
    ],
    ids=["bluetooth", "access point", "client", "detection", "disconnect"],
)
def test_the_largest_answer_fits_what_the_app_accepts(clock, report):
    """300 entries, each as long as it can be, in under the app's 256 KiB.

    Written as Home Assistant writes it, in UTF-8 and not as ASCII escapes.
    There are never as many finds; the places are as many as asked for here.
    """
    from biscuit_bridge.ha_devices import _MAX_MESSAGE_BYTES, HEARD_LIMIT

    table = HeardTable(clock=clock)
    table._places = dict.fromkeys(table._places, HEARD_LIMIT)
    most = 2**32 - 1
    table.count_frames(FrameCounts(most, most, most, most, most, -100, -100))
    for i in range(HEARD_LIMIT):
        report(table, f"02:00:00:00:{i >> 8:02X}:{i & 255:02X}")
    clock.now += KEEP_SECONDS - 0.1
    snapshot = table.snapshot(HEARD_LIMIT)
    assert len(snapshot["items"]) == HEARD_LIMIT and snapshot["frames"]
    assert len(json.dumps(snapshot, ensure_ascii=False).encode()) < _MAX_MESSAGE_BYTES - 1024


def test_it_can_be_filled_and_read_from_two_threads_at_once():
    """The serial reader has a thread of its own; the interface reads on the loop."""
    table = HeardTable(max_entries=50)
    failures: list[BaseException] = []

    def fill() -> None:
        try:
            for i in range(4000):
                table.bluetooth(bt(f"02:00:00:00:00:{i % 200:02X}"), "x")
        except BaseException as exc:
            failures.append(exc)

    threads = [threading.Thread(target=fill) for _ in range(2)]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        snapshot = table.snapshot(100)
        assert len(snapshot["items"]) == snapshot["total"] <= 50
    for thread in threads:
        thread.join()
    assert failures == []
