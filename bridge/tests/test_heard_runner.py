"""What the bridge's own Biscuit hears reaches the live list (ADR-0028).

The runner fills one ``HeardTable`` from the lines of the Biscuit on its own
transport, Bluetooth or serial. The operator's privacy options hold for the
list as they do for what is published: nothing weaker than ``min_rssi``, MAC
addresses as ``mac_mode`` says, randomised ones not at all with
``drop_randomised``.
"""

import asyncio

import pytest

from biscuit_bridge import runner as runner_module
from biscuit_bridge.ble_transport import DEVICE_NOT_FOUND, BluetoothError
from biscuit_bridge.commands import CommandError
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.heard import KEEP_SECONDS, HeardTable
from biscuit_bridge.identity import MacMode
from biscuit_bridge.runner import LINK_LOST, Runner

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
    assert heard(runner) == []
    assert runner.counts == {"bt": 0, "ap": 0, "sta": 0}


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
        self.stations: list[tuple] = []

    def publish_sta(self, *args) -> None:
        self.stations.append(args)


def test_a_station_is_published_under_the_id_the_list_shows(cfg):
    publisher = StationPublisher()
    runner = Runner(cfg, publisher)
    runner._on_line(f"DATA:STA:{FIXED},{RANDOM},36,2")
    [item] = heard(runner)
    [(obs, display_id)] = publisher.stations
    assert display_id == item["id"] != FIXED
    assert (obs.bssid, obs.channel, obs.rssi) == (RANDOM, 36, 2)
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
        assert runner.last_error == "wifi_busy"
        await runner._execute({"command": "run", "key": "scan_all"})
        assert runner.last_error == ""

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
        assert (runner.connected, runner.scan_state) == ("", "idle")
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
