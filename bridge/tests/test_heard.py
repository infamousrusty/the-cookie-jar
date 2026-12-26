"""What a Biscuit has heard lately (``heard.py``, ADR-0028).

One entry for each device, in memory, for a limited time and up to a limited
number. Subjects: what an entry says; how reports of one device add up; that
two devices are never taken for one, whatever they are shown as; the limits;
that an address is not kept; and that names from other people's radios arrive
as short printable text.
"""

import json
import threading

import pytest

from biscuit_bridge.heard import KEEP_SECONDS, MAX_ENTRIES, HeardTable
from biscuit_bridge.parser import APObservation, BTObservation, STAObservation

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
        "id": PHONE,
        "name": "Net",
        "detail": "[WPA2_PSK]",
        "channel": 36,
        "band": "5GHz",
        "network": "",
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


def test_the_address_is_not_kept_when_another_id_is_shown(table):
    table.bluetooth(bt(name="Phone"), "shown-id")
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
    assert table.snapshot(10)["crowded_out"] == 3
    clock.now += KEEP_SECONDS
    table.bluetooth(bt(PHONE), "id-1")
    assert (table.snapshot(10)["total"], table.snapshot(10)["crowded_out"]) == (1, 0)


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
    assert (snapshot["total"], snapshot["crowded_out"]) == (2, 1)
    with pytest.raises(ValueError):
        HeardTable(max_entries=0)


def test_a_flood_of_new_devices_stays_within_the_limit(table):
    for i in range(MAX_ENTRIES * 3):
        table.bluetooth(bt(f"02:00:00:00:{i >> 8:02X}:{i & 255:02X}"), str(i))
    assert len(table) == MAX_ENTRIES
    assert table.snapshot(10)["crowded_out"] == MAX_ENTRIES * 2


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
    assert table.snapshot(10)["crowded_out"] == 0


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
    assert item["detail"] == kept[:32]
    json.dumps(item, ensure_ascii=False).encode("utf-8")


def test_the_largest_answer_fits_what_the_app_accepts():
    """300 entries, each as long as it can be, in under the app's 256 KiB."""
    from biscuit_bridge.ha_devices import _MAX_MESSAGE_BYTES, HEARD_LIMIT

    table = HeardTable()
    for i in range(HEARD_LIMIT):
        # Four bytes a character, or two for one that JSON escapes.
        name = "\U0001f36a" * 100
        table.bluetooth(
            bt(f"02:00:00:00:{i >> 8:02X}:{i & 255:02X}", name=name, dev_type=name), "f" * 64
        )
    answer = json.dumps(table.snapshot(HEARD_LIMIT), ensure_ascii=False).encode()
    assert len(table.snapshot(HEARD_LIMIT)["items"]) == HEARD_LIMIT
    assert len(answer) < _MAX_MESSAGE_BYTES - 1024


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
