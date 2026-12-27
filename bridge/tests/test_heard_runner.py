"""What the bridge's own Biscuit hears reaches the live list (ADR-0028).

The runner fills one ``HeardTable`` from the lines of the Biscuit on its own
transport, Bluetooth or serial. The operator's privacy options hold for the
list as they do for what is published: nothing weaker than ``min_rssi``, MAC
addresses as ``mac_mode`` says, randomised ones not at all with
``drop_randomised``. Some of what a Biscuit hears is for the list alone: it is
not counted and does not leave over MQTT.
"""

import asyncio
import json

import pytest

from biscuit_bridge import runner as runner_module
from biscuit_bridge.audit import REFUSED
from biscuit_bridge.ble_transport import DEVICE_NOT_FOUND, BluetoothError
from biscuit_bridge.commands import CommandError
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.heard import KEEP_SECONDS, HeardTable
from biscuit_bridge.identity import MacMode
from biscuit_bridge.mqtt_publisher import MqttPublisher
from biscuit_bridge.runner import FROM_INTERFACE, LINK_LOST, OVER_MQTT, Runner
from biscuit_bridge.scan_state import ELSEWHERE
from biscuit_bridge.sighting import Sighting

FIXED = "00:11:22:33:44:55"
RANDOM = "02:11:22:33:44:55"  # locally administered


class StubPublisher:
    findings = ()

    def __getattr__(self, name):
        return lambda *_a, **_k: None


@pytest.fixture
def cfg(tmp_path):
    cfg = BridgeConfig()
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    cfg.privacy.mac_mode = MacMode.HASHED
    cfg.privacy.mac_hash_key = b"k" * 32
    cfg.privacy.min_rssi = -80
    return cfg


def heard(runner: Runner) -> list[dict]:
    return runner.heard.snapshot(100)["items"]


def test_each_kind_of_record_is_listed(cfg):
    runner = Runner(cfg, StubPublisher())
    runner._on_line(f"DATA:BT:Speaker,{FIXED},-60,CLASSIC")
    runner._on_line(f"DATA:AP:Home, no commas,{FIXED},36,-50,[WPA2_PSK]")
    runner._on_line(f"DATA:STA:{FIXED},-55")
    runner._on_line("STATUS:1:Ready")
    sta, ap, bt = heard(runner)
    assert (bt["kind"], bt["name"], bt["detail"], bt["rssi"]) == ("bt", "Speaker", "CLASSIC", -60)
    assert (ap["kind"], ap["name"], ap["id"], ap["channel"]) == ("ap", "Home, no commas", FIXED, 36)
    assert (sta["kind"], sta["rssi"]) == ("sta", -55)
    # Devices that may be a person's are shown under their pseudonym only.
    assert FIXED not in (bt["id"], sta["id"])
    assert bt["id"] == sta["id"] != ""


def test_the_signal_floor_holds_for_the_list_as_for_the_counts(cfg):
    runner = Runner(cfg, StubPublisher())
    runner._on_line(f"DATA:BT:Far,{FIXED},-81,BLE")
    runner._on_line(f"DATA:STA:{FIXED},-81")
    runner._on_line(f"DATA:AP:Far,{FIXED},36,-81,[OPEN]")
    runner._on_line(f"DATA:BEACON:Far,{FIXED},36,-81,[OPEN]")
    assert heard(runner) == []
    assert runner.counts == NOBODY
    runner.min_rssi = -81  # as a command sets it
    runner._on_line(f"DATA:AP:Far,{FIXED},36,-81,[OPEN]")
    assert (len(heard(runner)), runner.counts["ap"]) == (1, 1)


def test_randomised_addresses_are_left_out_when_the_operator_says_so(cfg):
    cfg.privacy.drop_randomised = True
    runner = Runner(cfg, StubPublisher())
    for mac in (RANDOM, FIXED):
        runner._on_line(f"DATA:BT:x,{mac},-60,BLE")
        runner._on_line(f"DATA:STA:{mac},-60")
    assert sorted(i["kind"] for i in heard(runner)) == ["bt", "sta"]
    cfg.privacy.drop_randomised = False
    runner._on_line(f"DATA:STA:{RANDOM},-60")
    assert len(heard(runner)) == 3


class StationPublisher(StubPublisher):
    """Keeps what goes out about Wi-Fi stations."""

    def __init__(self) -> None:
        self.stations: list[Sighting] = []

    def publish_sighting(self, seen) -> None:
        self.stations.append(seen)


def test_a_station_is_published_under_the_id_the_list_shows(cfg):
    publisher = StationPublisher()
    runner = Runner(cfg, publisher)
    runner._on_line(f"DATA:STA:{FIXED},{RANDOM},36,2")
    [item] = heard(runner)
    [seen] = publisher.stations
    assert seen.id == item["id"] != FIXED
    assert (seen.network, seen.channel, seen.rssi) == (RANDOM, 36, 2)
    assert (item["network"], item["channel"], item["rssi"]) == (RANDOM, 36, 2)


def test_a_dropped_or_unnamed_station_is_counted_but_not_published(cfg):
    cfg.privacy.drop_randomised = True
    publisher = StationPublisher()
    runner = Runner(cfg, publisher)
    runner._on_line(f"DATA:STA:{RANDOM},{FIXED},6,-50")
    runner._on_line("DATA:STA:something,else")
    assert (publisher.stations, heard(runner), runner.counts["sta"]) == ([], [], 2)


@pytest.mark.parametrize(("mode", "shown"), [(MacMode.RAW, FIXED), (MacMode.TRUNCATED, "00:11:22")])
def test_the_mac_mode_decides_what_is_shown(cfg, mode, shown):
    cfg.privacy.mac_mode = mode
    runner = Runner(cfg, StubPublisher())
    runner._on_line(f"DATA:BT:x,{FIXED},-60,BLE")
    [item] = heard(runner)
    assert item["id"].startswith(shown)
    assert (FIXED in item["id"]) is (mode is MacMode.RAW)


class RecordingPublisher:
    """Keeps whatever goes out, by any way there is."""

    findings = ()

    def __init__(self) -> None:
        self.sent: list[tuple] = []

    def __getattr__(self, name):
        return lambda *args, **_k: self.sent.append((name, *args))


NOBODY = {"bt": 0, "ap": 0, "sta": 0}
BY_NAME = f"DATA:PROBE:{RANDOM},Net,6,-60"
LEFT = f"DATA:DEAUTH:{RANDOM},{FIXED},{FIXED},6,-60,disassoc"
# What a scan was looking for, each with a randomised address.
FINDS = {
    "pwnagotchi": f"DATA:PWN:Rex,{RANDOM},6,-60,pwnagotchi,12",
    "pineapple": f"DATA:PINE:Net,{RANDOM},6,-60,oui",
    "flock": f"DATA:FLOCK:{RANDOM},Camera,-60,SN1,name",
    "meta": f"DATA:META:{RANDOM},Glasses,-60,01AB,company",
    "nyanbox": f"DATA:NYANBOX:{RANDOM},Badge,-60,7,1.2,Novice,1,0",
    "biscuit": f"DATA:BISCUIT:{RANDOM},Kitchen,-60,name,Mini",
}
LIVE_ONLY = {"": BY_NAME, "disconnect": LEFT, **FINDS}


@pytest.mark.parametrize("what", LIVE_ONLY)
def test_what_is_for_the_live_list_alone_goes_nowhere_else(cfg, what):
    publisher = RecordingPublisher()
    runner = Runner(cfg, publisher)
    runner._on_line(LIVE_ONLY[what])
    [item] = heard(runner)
    assert (item["kind"], item["what"]) == ("find" if what else "sta", what)
    assert (publisher.sent, runner.counts) == ([], NOBODY)


@pytest.mark.parametrize("line", LIVE_ONLY.values(), ids=lambda line: line.split(":")[1])
def test_the_signal_floor_holds_for_what_is_only_listed(cfg, line):
    runner = Runner(cfg, StubPublisher())
    runner._on_line(line.replace("-60", "-81"))
    assert heard(runner) == []
    runner._on_line(line.replace("-60", "-80"))
    assert len(heard(runner)) == 1


@pytest.mark.parametrize("line", [BY_NAME, LEFT])
def test_a_frame_that_came_without_a_signal_is_listed(cfg, line):
    runner = Runner(cfg, StubPublisher())
    runner._on_line(line.replace("-60", ""))
    assert [i["rssi"] for i in heard(runner)] == [None]


def test_a_client_that_asks_with_a_randomised_address_is_dropped_on_request(cfg):
    cfg.privacy.drop_randomised = True
    runner = Runner(cfg, StubPublisher())
    runner._on_line(BY_NAME)
    assert heard(runner) == []
    runner._on_line(BY_NAME.replace(RANDOM, FIXED))
    assert [i["asks"] for i in heard(runner)] == [["Net"]]


def test_a_device_that_leaves_with_a_randomised_address_is_dropped_on_request(cfg):
    cfg.privacy.drop_randomised = True
    runner = Runner(cfg, StubPublisher())
    runner._on_line(LEFT)
    assert heard(runner) == []
    # From a network, also one whose address looks randomised: always listed.
    runner._on_line(f"DATA:DEAUTH:{RANDOM},{FIXED},{RANDOM},6,-60,deauth")
    assert [i["detail"] for i in heard(runner)] == ["deauth one"]


@pytest.mark.parametrize("what", FINDS)
def test_what_was_searched_for_is_listed_whatever_its_address(cfg, what):
    """To leave it out would read as "there is none here"."""
    cfg.privacy.drop_randomised = True
    runner = Runner(cfg, StubPublisher())
    runner._on_line(FINDS[what])
    assert [i["what"] for i in heard(runner)] == [what]


def test_a_network_is_shown_as_the_sender_of_a_disconnect_and_a_device_is_not(cfg):
    runner = Runner(cfg, StubPublisher())
    runner._on_line(f"DATA:DEAUTH:{FIXED},{RANDOM},{FIXED},6,-60,deauth")
    runner._on_line(LEFT)
    device, network = heard(runner)
    assert (network["id"], network["network"], network["detail"]) == (FIXED, FIXED, "deauth one")
    assert (device["network"], device["detail"]) == (FIXED, "disassoc one")
    # Neither the device that left nor the one that was told to.
    assert RANDOM not in repr((device, network))


def test_only_an_access_point_that_was_found_is_shown_by_its_address(cfg):
    runner = Runner(cfg, StubPublisher())
    for line in FINDS.values():
        runner._on_line(line)
    assert {i["what"] for i in heard(runner) if i["id"] == RANDOM} == {"pineapple"}
    assert len({i["id"] for i in heard(runner)}) == 2  # one pseudonym for the rest


def test_a_beacon_is_listed_and_counted_but_not_published(cfg):
    publisher = RecordingPublisher()
    runner = Runner(cfg, publisher)
    for _ in range(3):
        runner._on_line(f"DATA:BEACON:Net,{FIXED},36,-50,[WPA2_PSK]")
    assert publisher.sent == []
    runner._on_line(f"DATA:AP:Net,{FIXED},36,-55,[WPA2_PSK]")
    [(name, seen)] = publisher.sent
    assert (name, seen.kind, seen.id, seen.rssi) == ("publish_sighting", "ap", FIXED, -55)
    [item] = heard(runner)  # one network, however it was heard
    assert (item["kind"], item["seen"], runner.counts["ap"]) == ("ap", 4, 4)


@pytest.mark.parametrize(
    ("record", "detail"),
    [
        (f"FINDMY:{FIXED},-60,FMNA,1", "FMNA"),
        (f"IBEACON:{FIXED},-60,0a0b0c0d-0000-4000-8000-00000000000f,1,2,-59,1", "IBEACON"),
    ],
)
def test_a_tracker_and_an_ibeacon_are_bluetooth_devices_like_any_other(cfg, record, detail):
    publisher = RecordingPublisher()
    runner = Runner(cfg, publisher)
    runner._on_line("DATA:" + record)
    [item] = heard(runner)
    [(name, seen)] = publisher.sent
    assert (item["kind"], item["detail"], runner.counts["bt"]) == ("bt", detail, 1)
    assert (name, seen.kind, seen.id) == ("publish_sighting", "bt", item["id"])
    assert item["id"] != FIXED


def test_the_numbers_of_an_ibeacon_are_shown_but_not_published(cfg):
    """They name one beacon for good, which its pseudonym is there to avoid."""

    sent: list[str] = []
    publisher = MqttPublisher(cfg)
    publisher._publish = lambda _topic, payload, **_how: sent.append(payload)  # type: ignore[method-assign]
    number = "0A0B0C0D-0000-4000-8000-00000000000F"
    runner = Runner(cfg, publisher)
    runner._on_line(f"DATA:IBEACON:{FIXED},-60,{number},1,2,-59,1")
    [item] = heard(runner)
    assert item["name"] == f"{number} 1/2"
    [payload] = sent
    assert json.loads(payload)["type"] == "IBEACON" and number not in payload


def test_frame_counts_are_shown_and_go_nowhere_else(cfg):
    publisher = RecordingPublisher()
    runner = Runner(cfg, publisher)
    runner._on_line("DATA:STATS:1,2,3,4,5,-90,-30")
    runner._on_line("DATA:STATS:11,2,3,4,5,-90,-30")
    snapshot = runner.heard.snapshot(10)
    assert (snapshot["frames"]["beacons"], snapshot["items"]) == (11, [])
    assert (publisher.sent, runner.counts) == ([], NOBODY)


class FakeClient:
    """A Biscuit that answers, unless its address is in ``away``; it can say one line first."""

    away: tuple[str, ...] = ()
    first_line = ""
    is_connected = True

    def __init__(self, address, on_line):
        self.address, self.on_line = address, on_line

    async def connect(self):
        if self.address in self.away:
            raise BluetoothError(DEVICE_NOT_FOUND, "not in range")
        if self.first_line:
            self.on_line(self.first_line)

    async def disconnect(self):
        pass

    async def send(self, command):
        pass


@pytest.fixture
def ble(cfg, monkeypatch):
    client = type("Client", (FakeClient,), {})
    monkeypatch.setattr(runner_module, "BiscuitBleClient", client)
    cfg.transport = "ble"
    return client


def test_the_list_is_about_one_biscuit(cfg, ble):
    """Connecting to another starts a new list; the same one again goes on with it."""

    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        runner._on_line(f"DATA:BT:x,{FIXED},-60,BLE")
        await runner._disconnect()
        assert (runner.connected, runner.heard_from) == ("", "AA:BB:CC:00:00:01")
        assert len(runner.heard) == 1
        await runner._connect("aa:bb:cc:00:00:01")  # the same one, typed by hand
        assert len(runner.heard) == 1
        await runner._connect("AA:BB:CC:00:00:02")
        assert (len(runner.heard), runner.heard_from) == (0, "AA:BB:CC:00:00:02")

    asyncio.run(scenario())


def test_a_connect_that_fails_costs_nothing(cfg, ble):
    """The other Biscuit is not there: what the first one heard can still be read."""
    ble.away = ("AA:BB:CC:00:00:02",)

    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        runner._on_line(f"DATA:BT:x,{FIXED},-60,BLE")
        with pytest.raises(BluetoothError):
            await runner._connect("AA:BB:CC:00:00:02")
        assert (runner.connected, runner.heard_from) == ("", "AA:BB:CC:00:00:01")
        assert len(runner.heard) == 1

    asyncio.run(scenario())


def test_what_another_biscuit_says_while_connecting_is_not_mixed_in(cfg, ble):
    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        runner._on_line(f"DATA:BT:first,{FIXED},-60,BLE")
        ble.first_line = f"DATA:BT:second,{RANDOM},-60,BLE"
        await runner._connect("AA:BB:CC:00:00:02")
        assert [i["name"] for i in heard(runner)] == ["second"]

    asyncio.run(scenario())


def test_a_new_command_takes_back_what_was_said_about_the_last_one(cfg, ble):
    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        await runner._execute({"command": "run", "key": "scan_all"})
        runner._on_line("ERROR:wifi_busy")
        assert (runner.last_error, runner.problem) == ("biscuit_error", "wifi_busy")
        await runner._execute({"command": "run", "key": "scan_all"})
        assert (runner.last_error, runner.problem) == ("", "")

    asyncio.run(scenario())


def test_a_scan_that_the_biscuit_rejects_is_not_shown_as_running(cfg, ble):
    publisher = RecordingPublisher()

    async def scenario():
        runner = Runner(cfg, publisher)
        await runner._connect("AA:BB:CC:00:00:01")
        assert runner.doing() == {
            "connected": True,
            "scan_state": "idle",
            "scan_known": False,
            "scan_told": ELSEWHERE,  # by whoever connected to it
        }
        await runner._execute({"command": "run", "key": "sniffbt", "args": "type=flipper"})
        runner._on_line("RSP:sniffbt:OK")
        assert (runner.scan.key, runner.scan.kind, runner.last_error) == ("sniffbt", "flipper", "")
        runner._on_line("RSP:sniffbt:ERROR:wifi_busy")
        assert runner.doing() == {
            "connected": True,
            "scan_state": "idle",
            "scan_known": False,
            "scan_told": "rejected",
        }
        assert (runner.last_error, runner.problem) == ("biscuit_refused", "wifi_busy")
        # And whoever follows the scan over MQTT is told.
        states = [args for name, *args in publisher.sent if name == "publish_scan_state"]
        assert states[-2:] == [["sniffbt"], ["idle"]]

    asyncio.run(scenario())


@pytest.mark.parametrize("line", ["RSP:scanall:ERROR:{}", "ERROR:{}"])
def test_what_a_biscuit_says_went_wrong_is_for_the_administrator_only(cfg, ble, caplog, line):
    """It is free text from a device: it may name one, and is not for a broker or a log."""
    publisher = RecordingPublisher()
    caplog.set_level("DEBUG")

    async def scenario():
        runner = Runner(cfg, publisher)
        await runner._connect("AA:BB:CC:00:00:01")
        await runner._execute({"command": "run", "key": "scan_all"})
        runner._on_line(line.format(f"busy with {FIXED}\x1b[2J" + "x" * 200))
        assert runner.problem.startswith("busy with (address)[2Jx")
        assert len(runner.problem) <= 64
        published = repr(publisher.sent) + repr(runner.state_snapshot())
        assert "busy with" not in published + caplog.text
        # Said about the scan before, and not about whatever comes next.
        runner._on_line("RSP:scanall:ERROR")
        assert runner.problem == "refused"

    asyncio.run(scenario())


def test_another_connection_begins_with_nothing_known_about_the_scan(cfg, ble):
    publisher = RecordingPublisher()

    async def scenario():
        runner = Runner(cfg, publisher)
        await runner._connect("AA:BB:CC:00:00:01")
        await runner._execute({"command": "run", "key": "scan_all"})
        await runner._execute({"command": "disconnect"})
        assert runner.doing()["scan_told"] is None  # nobody to ask
        await runner._connect("AA:BB:CC:00:00:01")
        assert (runner.scan.key, runner.scan.known, runner.scan.told) == ("idle", False, "")
        states = [args for name, *args in publisher.sent if name == "publish_scan_state"]
        assert states[-1] == ["idle"]

    asyncio.run(scenario())


def test_an_attack_the_interface_refused_goes_on_record(cfg, tmp_path):
    log = tmp_path / "audit.jsonl"
    cfg.attacks.audit_log = str(log)
    runner = Runner(cfg, StubPublisher())

    async def scenario():
        for key in ("atk_rickroll", "scan_all", "nonsense"):  # a scan is not, nor no command
            runner.note_from_interface(REFUSED, key, FROM_INTERFACE, "attacks_disabled")

    asyncio.run(scenario())
    [entry] = map(json.loads, log.read_text(encoding="utf-8").splitlines())
    assert (entry["event"], entry["command"]) == ("refused", "atk_rickroll")
    assert entry["detail"] == "attacks_disabled"


def test_an_attack_that_finds_no_biscuit_goes_on_record_too(cfg, ble, tmp_path):
    log = tmp_path / "audit.jsonl"
    cfg.attacks.audit_log = str(log)
    cfg.attacks.enabled = True
    cfg.legal.require_acceptance = False
    attack = {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"}

    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        await runner._execute(attack)
        ble.is_connected = False
        for payload in (attack, attack, {"command": "run", "key": "scan_all"}):
            with pytest.raises(CommandError, match="not_connected"):
                await runner._execute(payload)

    asyncio.run(scenario())
    entries = list(map(json.loads, log.read_text(encoding="utf-8").splitlines()))
    assert {entry["command"] for entry in entries} == {"atk_rickroll"}
    assert [(entry["event"], entry["detail"]) for entry in entries] == [
        ("attempt", ""),
        ("sent", ""),
        ("refused", "not_connected"),
        ("refused", "not_connected"),
    ]


def test_a_command_that_came_over_mqtt_is_told_apart_from_the_apps_own(cfg, ble):
    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        for source, told in ((FROM_INTERFACE, "scan_all"), (OVER_MQTT, ELSEWHERE)):
            await runner._execute({"command": "run", "key": "scan_all"}, source)
            doing = runner.doing()
            assert (doing["scan_state"], doing["scan_told"]) == ("scan_all", told)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("looking_for", "reported", "found_by"),
    [("flipper", "BLE", "flipper"), ("axon", "AXON", "axon"), ("axon", "BLE", "")],
)
def test_a_bluetooth_device_is_listed_with_the_scan_that_looked_for_it(
    cfg, ble, looking_for, reported, found_by
):
    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        for key, args in (("stopscan", ""), ("sniffbt", f"type={looking_for}")):
            await runner._execute({"command": "run", "key": key, "args": args})
        runner._on_line(f"DATA:BT:x,{FIXED},-60,{reported}")
        [item] = heard(runner)
        assert (item["kind"], item["found_by"]) == ("bt", found_by)

    asyncio.run(scenario())


def test_a_command_that_finds_the_link_gone_says_so(cfg, ble):
    """Nothing else notices: until then the Biscuit is shown as connected."""

    async def scenario():
        runner = Runner(cfg, StubPublisher())
        await runner._connect("AA:BB:CC:00:00:01")
        runner._on_line(f"DATA:BT:x,{FIXED},-60,BLE")
        runner._on_line("ERROR:wifi_busy")
        ble.is_connected = False
        with pytest.raises(CommandError, match="not_connected"):
            await runner._execute({"command": "run", "key": "scan_all"})
        assert (runner.connected, runner.scan.key, runner.scan.known) == ("", "idle", False)
        assert runner.last_error == LINK_LOST
        assert len(runner.heard) == 1  # what it heard can still be read
        # Asking once more changes nothing.
        with pytest.raises(CommandError, match="not_connected"):
            await runner._execute({"command": "run", "key": "scan_all"})
        assert runner.last_error == LINK_LOST

    asyncio.run(scenario())


def test_what_is_too_old_is_forgotten_while_nothing_is_heard_or_read(cfg, monkeypatch):
    monkeypatch.setattr(runner_module, "EXPIRE_EVERY_SECONDS", 0.01)
    cfg.transport = "uart"

    async def scenario():
        now = [1000.0]
        runner = Runner(cfg, StubPublisher())
        runner.heard = HeardTable(clock=lambda: now[0])
        runner._on_line(f"DATA:BT:x,{FIXED},-60,BLE")
        running = asyncio.create_task(runner.run())
        now[0] += KEEP_SECONDS
        for _ in range(200):
            if not runner.heard._entries:
                break
            await asyncio.sleep(0.01)
        assert not runner.heard._entries
        runner.stop()
        await asyncio.wait_for(running, 5)

    asyncio.run(scenario())


def test_the_list_is_not_in_the_state_the_bridge_publishes(cfg):
    """``get_status`` answers over MQTT with the snapshot: no observation goes out in it."""
    runner = Runner(cfg, StubPublisher())
    runner._on_line(f"DATA:BT:Speaker,{FIXED},-60,BLE")
    assert "Speaker" not in repr(runner.state_snapshot())
