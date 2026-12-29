"""The bridge's Bluetooth client against a simulated Biscuit."""

from __future__ import annotations

import asyncio
import inspect
from functools import wraps

import pytest
from bumble.device import Peer

from biscuit_bridge import ble_transport, link, pauses
from biscuit_bridge.ble_transport import (
    BLUETOOTH_FAILED,
    COMMAND_NOT_SENT,
    DEVICE_NOT_FOUND,
    LINK_LOST,
    BiscuitBleClient,
    BluetoothError,
    discover,
)
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.link import LinkState
from biscuit_bridge.runner import Runner
from biscuit_bridge.stops import STOP_LIMIT, STOP_NOT_CONFIRMED

from .biscuit import (
    ADDRESS,
    ADVERTISING_INTERVAL_MS,
    SETTINGS,
    SimulatedBiscuit,
    device,
    documented_answers,
)
from .radio import Radio

OTHER_ADDRESS = "F0:F1:F2:F3:F4:02"
SEARCH_SECONDS = 0.2
LIMIT_SECONDS = 20  # of a whole test; one that hangs fails instead
LARGEST_VALUE = 512  # that a characteristic can hold, whatever the link carries


class Bench:
    """A Biscuit in range of this host, and what the bridge received from it."""

    def __init__(self) -> None:
        self.radio = Radio()
        self.biscuit = SimulatedBiscuit(self.radio.link)
        self.lines: list[str] = []
        self.losses = 0

    def client(self, address: str = ADDRESS) -> BiscuitBleClient:
        return BiscuitBleClient(address, self.lines.append, self._on_lost)

    def _on_lost(self) -> None:
        self.losses += 1

    async def connected(self) -> BiscuitBleClient:
        client = self.client()
        await client.connect()
        return client


def on_the_bench(test):
    """Run an async test with a ``Bench``, on a loop of its own, within a time limit."""

    @wraps(test)
    def run(monkeypatch, **arguments):
        async def body() -> None:
            bench = Bench()
            monkeypatch.setattr(ble_transport, "BleakClient", bench.radio.client)
            monkeypatch.setattr(ble_transport, "BleakScanner", bench.radio.scanner)
            monkeypatch.setattr(ble_transport, "SETTLE_SECONDS", 0.0)
            monkeypatch.setattr(pauses, "FIRST_PAUSE", 0.05)
            await bench.radio.start()
            await bench.biscuit.appear()
            async with asyncio.timeout(LIMIT_SECONDS):
                await test(bench, **arguments)

        asyncio.run(body())

    # pytest passes what the test names, but not the bench, which is made above.
    names = [p for name, p in inspect.signature(test).parameters.items() if name != "bench"]
    given = inspect.Parameter("monkeypatch", inspect.Parameter.POSITIONAL_OR_KEYWORD)
    run.__signature__ = inspect.Signature([given, *names])
    return run


async def until(condition) -> None:
    """Wait for something to become true; the limit of the test ends it otherwise."""
    while not condition():
        await asyncio.sleep(0.005)


# -- the simulated device itself ---------------------------------------------------


@on_the_bench
async def test_the_simulated_biscuit_answers_a_client_that_is_not_ours(bench):
    """So that a fault in it is not taken for one in the bridge, or hidden by one."""
    bench.biscuit.answers = documented_answers()
    phone = device("phone", OTHER_ADDRESS, bench.radio.link)
    await phone.power_on()
    peer = Peer(await phone.connect(ADDRESS))
    await peer.discover_all()
    services = {str(s.uuid).lower(): s for s in peer.services}
    biscuit = services["4fafc201-1fb5-459e-8fcc-c5c9c331914b"]
    command, response, status, _settings = biscuit.characteristics
    got: list[bytes] = []
    await command.write_value(b"CMD:stopscan:")
    assert got == []  # not subscribed yet, so nothing is sent
    await response.subscribe(got.append)
    await command.write_value(b"CMD:stopscan:")
    await until(lambda: got)
    assert got == [b"RSP:stopscan:OK\n"]
    assert await status.read_value() == b'{"status":"idle"}'


# -- finding ---------------------------------------------------------------------


@on_the_bench
async def test_a_biscuit_is_found_by_its_service(bench):
    other = SimulatedBiscuit(
        bench.radio.link,
        OTHER_ADDRESS,
        name="Biscuit",  # the name is no proof
        advertised="4fafc201-1fb5-459e-8fcc-c5c9c331914c",
    )
    await other.appear()
    found = await discover(SEARCH_SECONDS)
    assert [(d.address, d.name) for d in found] == [(ADDRESS, "Biscuit")]
    assert found[0].rssi is not None and found[0].rssi < 0


@on_the_bench
async def test_a_biscuit_that_came_back_under_another_address(bench):
    client = await bench.connected()
    await bench.biscuit.move_to(OTHER_ADDRESS)
    await until(lambda: not client.is_connected)
    assert [d.address for d in await discover(SEARCH_SECONDS)] == [OTHER_ADDRESS]
    with pytest.raises(BluetoothError) as failed:
        await bench.client(ADDRESS).connect()
    assert failed.value.code == DEVICE_NOT_FOUND
    again = bench.client(OTHER_ADDRESS)
    await again.connect()
    assert again.is_connected


# -- connecting ------------------------------------------------------------------


@on_the_bench
async def test_the_first_answer_is_not_missed(bench):
    """The subscription comes before the first write, or this line would be lost."""
    bench.biscuit.answers = {"TIME:SYNC:": ["STATUS:1:Ready"]}
    await bench.connected()
    await until(lambda: bench.lines)
    assert bench.lines == ["STATUS:1:Ready"]
    (sync,) = bench.biscuit.commands
    assert sync.startswith("TIME:SYNC:20") and sync.endswith(":")


@on_the_bench
async def test_a_device_without_the_response_characteristic_is_refused_and_released(
    bench,
):
    await bench.biscuit.vanish()
    plain = device("Lamp", ADDRESS, bench.radio.link)
    await plain.power_on()
    await plain.start_advertising(
        advertising_interval_min=ADVERTISING_INTERVAL_MS,
        advertising_interval_max=ADVERTISING_INTERVAL_MS,
    )
    client = bench.client()
    with pytest.raises(BluetoothError) as failed:
        await client.connect()
    assert failed.value.code == BLUETOOTH_FAILED
    await client.disconnect()  # what the runner does after a failed connect
    await until(lambda: not plain.connections)
    assert not client.is_connected


@on_the_bench
async def test_disconnecting_leaves_the_biscuit_free_for_another_client(bench):
    client = await bench.connected()
    await client.disconnect()
    await client.disconnect()  # a second time does no harm
    assert not client.is_connected
    assert bench.losses == 0  # it was asked for
    await until(lambda: not bench.biscuit.connected)
    await bench.connected()


@on_the_bench
async def test_a_link_that_ends_while_it_is_made_is_a_failed_connect(bench):
    """Not a lost link: the runner would restore what it never had."""
    client = await bench.connected()
    await client.disconnect()
    ble_transport.SETTLE_SECONDS = 0.1  # put back by the bench
    connecting = asyncio.create_task(client.connect())
    await until(lambda: bench.biscuit.connected and client.is_connected)
    await asyncio.sleep(0.05)
    await bench.biscuit.drop_link()
    with pytest.raises(BluetoothError) as failed:
        await connecting
    assert failed.value.code == LINK_LOST
    assert bench.losses == 0


# -- commands ----------------------------------------------------------------------


@on_the_bench
async def test_commands_go_to_the_command_characteristic_only(bench):
    client = await bench.connected()
    await client.send("CMD:sniffbt:type=all")
    await client.send("CMD:stopscan:")
    await until(lambda: len(bench.biscuit.commands) == 3)
    assert bench.biscuit.commands[1:] == ["CMD:sniffbt:type=all", "CMD:stopscan:"]
    assert bench.biscuit.written[SETTINGS] == []


@on_the_bench
async def test_the_status_is_read(bench):
    client = await bench.connected()
    assert await client.read_status() == b'{"status":"idle"}'


@on_the_bench
async def test_a_command_longer_than_one_write_is_refused_whole(bench):
    """Never a shortened command: its beginning could mean something else."""
    client = await bench.connected()
    longest = "CMD:x:" + "a" * (LARGEST_VALUE - 6)
    await client.send(longest)
    with pytest.raises(BluetoothError) as failed:
        await client.send(longest + "aaa")
    assert failed.value.code == COMMAND_NOT_SENT
    await until(lambda: len(bench.biscuit.commands) == 2)
    await asyncio.sleep(0.05)
    assert bench.biscuit.commands[1:] == [longest]
    assert client.is_connected


# -- lines ---------------------------------------------------------------------------


@on_the_bench
async def test_a_line_split_over_five_notifications(bench):
    await bench.connected()
    line = "DATA:BT:Café,02:00:00:00:00:01,-61,BLE"  # the accent is cut in two
    data = f"{line}\n".encode()
    assert (len(data), data[11:13]) == (40, "é".encode())
    bench.biscuit.notification_bytes = 12
    await bench.biscuit.send(data[:12])
    bench.biscuit.notification_bytes = 7
    await bench.biscuit.send(data[12:])
    await until(lambda: bench.lines)
    assert bench.lines == [line]


@on_the_bench
async def test_half_a_line_is_not_continued_on_the_next_link(bench):
    client = await bench.connected()
    await bench.biscuit.send(b"DATA:BT:Half")
    await asyncio.sleep(0.05)
    await bench.biscuit.drop_link()
    await until(lambda: not client.is_connected)
    await client.connect()
    await bench.biscuit.say("STATUS:1:Ready")
    await until(lambda: bench.lines)
    assert bench.lines == ["STATUS:1:Ready"]


# -- losing the link -----------------------------------------------------------------


@pytest.mark.parametrize("how", ["drop_link", "vanish"])
@on_the_bench
async def test_a_link_lost_while_idle(bench, how):
    client = await bench.connected()
    await getattr(bench.biscuit, how)()
    await until(lambda: not client.is_connected)
    assert bench.losses == 1
    for operation in (client.send("CMD:stopscan:"), client.read_status()):
        with pytest.raises(BluetoothError) as failed:
            await operation
        assert failed.value.code == LINK_LOST
    await client.disconnect()


@on_the_bench
async def test_a_link_lost_during_an_operation_ends_it(bench):
    client = await bench.connected()
    bench.biscuit.silent = True
    reading = asyncio.ensure_future(client.read_status())
    await asyncio.sleep(0.05)
    assert not reading.done()
    await bench.biscuit.drop_link()
    with pytest.raises(BluetoothError) as failed:
        await reading
    assert failed.value.code == LINK_LOST
    assert not client.is_connected


@on_the_bench
async def test_a_silent_biscuit_does_not_hold_up_a_command(bench):
    """Commands are written without a response, so a Stop goes out at once."""
    client = await bench.connected()
    bench.biscuit.silent = True
    async with asyncio.timeout(1):
        await client.send("CMD:stopscan:")
    await until(lambda: bench.biscuit.commands[-1] == "CMD:stopscan:")
    assert bench.lines == []


# -- the whole way, through the runner ---------------------------------------------------


class Published:
    """The runner's MQTT side, kept in memory."""

    findings = ()

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        return lambda *args, **_options: self.calls.append((name, *args))

    def link(self) -> list[tuple[str, str]]:
        """What was said about the link, in order, each change once."""
        said = [c for c in self.calls if c[0] in ("publish_link", "publish_connected")]
        return [c for c, before in zip(said, [None, *said], strict=False) if c != before]


def bridge(tmp_path) -> Runner:
    cfg = BridgeConfig()
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    cfg.ble.discover_timeout = SEARCH_SECONDS
    cfg.ble.link_state = str(tmp_path / "link.json")
    cfg.privacy.mac_hash_key = b"k" * 32
    return Runner(cfg, Published())


@on_the_bench
async def test_find_connect_scan_and_stop(bench, tmp_path):
    bench.biscuit.answers = documented_answers()
    runner = bridge(tmp_path)
    running = asyncio.create_task(runner.run())

    async def carry_out(**payload) -> None:
        await runner.submit_command(payload)

    await until(lambda: runner.devices)
    assert [d.address for d in runner.devices] == [ADDRESS]
    await carry_out(command="connect", address=ADDRESS)
    await until(lambda: runner.connected == ADDRESS)
    await carry_out(command="start_bt_scan")
    await until(lambda: runner.counts["bt"] == 2)
    assert runner.scan.key == "bt"
    await carry_out(command="start_wifi_scan", mode="all")
    await until(lambda: runner.counts["ap"] == 1 and runner.counts["sta"] == 1)
    await carry_out(command="stop_scan")
    await until(lambda: runner.scan.key == "idle")
    assert bench.biscuit.commands[-1] == "CMD:stopscan:"
    assert {i["name"] for i in runner.heard.snapshot(10)["items"] if i["kind"] != "sta"} == {
        "Lamp",
        "",
        "Example, with a comma",
    }

    runner.stop()
    assert await running == 0
    await until(lambda: not bench.biscuit.connected)


@on_the_bench
async def test_a_lost_link_is_said_at_once_and_restored_without_the_scan(bench, tmp_path):
    bench.biscuit.answers = documented_answers()
    runner = bridge(tmp_path)
    running = asyncio.create_task(runner.run())
    await runner.submit_command({"command": "connect", "address": ADDRESS})
    await runner.submit_command({"command": "start_bt_scan"})
    await until(lambda: runner.scan.key == "bt")
    runner.pub.calls.clear()

    before = asyncio.get_running_loop().time()
    await bench.biscuit.drop_link()
    await until(lambda: runner.link.state is LinkState.RECONNECTING)
    assert asyncio.get_running_loop().time() - before < 0.5
    assert (runner.connected, runner.scan.key, runner.last_error) == ("", "idle", LINK_LOST)
    assert runner.pub.link() == [("publish_connected", ""), ("publish_link", "reconnecting")]
    sent = len(bench.biscuit.commands)

    await until(lambda: runner.connected == ADDRESS)
    assert (runner.link.state, runner.last_error) == (LinkState.CONNECTED, "")
    await until(lambda: len(bench.biscuit.commands) > sent)
    # The clock was set again, and nothing else was started.
    assert [c[:10] for c in bench.biscuit.commands[sent:]] == ["TIME:SYNC:"]
    assert runner.scan.key == "idle"
    await until(lambda: runner.state_snapshot()["health"] == {"status": "idle"})

    await runner.submit_command({"command": "disconnect"})
    await until(lambda: not bench.biscuit.connected)
    await asyncio.sleep(0.5)
    assert not bench.biscuit.connected
    assert runner.link.state is LinkState.DISCONNECTED
    runner.stop()
    assert await running == 0


PROBES = {"command": "run", "key": "sniff_probe"}


async def scanning(bench, tmp_path) -> tuple[Runner, asyncio.Task[int]]:
    """A bridge that has started a scan on the Biscuit."""
    runner = bridge(tmp_path)
    running = asyncio.create_task(runner.run())
    await runner.submit_command({"command": "connect", "address": ADDRESS})
    await runner.submit_command(PROBES)
    await until(lambda: bench.biscuit.commands[-1:] == ["CMD:sniffprobe:"])
    return runner, running


@pytest.mark.parametrize("closing", ["disconnect", "connect", "the end of the app"])
@on_the_bench
async def test_what_runs_is_stopped_before_the_link_is_closed(bench, tmp_path, closing):
    bench.biscuit.answers = documented_answers()
    runner, running = await scanning(bench, tmp_path)
    sent = len(bench.biscuit.commands)
    if closing == "the end of the app":
        runner.stop()
        await running
    else:
        await runner.submit_command({"command": closing, "address": ADDRESS})
        if closing == "disconnect":
            # The state is the operator's wish, and is there before the link has ended.
            await until(lambda: not runner.connected)
        else:
            await until(lambda: runner.scan.key == "idle" and runner.connected)
    assert bench.biscuit.commands[sent] == "CMD:stopscan:"
    assert [c for c in bench.biscuit.commands[sent + 1 :] if not c.startswith("TIME:")] == []
    assert runner.last_error == ""
    runner.stop()
    assert await running == 0


@on_the_bench
async def test_a_stop_without_an_answer_holds_nothing_up_and_is_said(bench, tmp_path, caplog):
    bench.biscuit.answers = documented_answers()
    runner, running = await scanning(bench, tmp_path)
    bench.biscuit.silent = True
    before = asyncio.get_running_loop().time()
    await runner.submit_command({"command": "disconnect"})
    await until(lambda: runner.link.state is LinkState.DISCONNECTED and not runner.connected)
    await until(lambda: runner.last_error)
    assert asyncio.get_running_loop().time() - before < STOP_LIMIT + 1
    assert runner.last_error == STOP_NOT_CONFIRMED
    assert "may still be running" in caplog.text
    # The next connection to the same Biscuit begins with it.
    bench.biscuit.silent = False
    sent = len(bench.biscuit.commands)
    await runner.submit_command({"command": "connect", "address": ADDRESS})
    await until(lambda: runner.connected == ADDRESS and not runner.stops)
    assert [c for c in bench.biscuit.commands[sent:] if c[:5] != "TIME:"] == ["CMD:stopscan:"]
    assert runner.last_error == ""
    runner.stop()
    assert await running == 0


@on_the_bench
async def test_a_scan_outlives_a_lost_link_and_so_does_its_stop(bench, tmp_path):
    bench.biscuit.answers = documented_answers()
    runner, running = await scanning(bench, tmp_path)
    await bench.biscuit.drop_link()
    await until(lambda: runner.link.state is LinkState.RECONNECTING)
    await until(lambda: runner.connected == ADDRESS)
    runner.stop()
    assert await running == 0
    assert bench.biscuit.commands[-1] == "CMD:stopscan:"


@pytest.mark.parametrize("asked", ["disconnect", "connect", "connect to another"])
@on_the_bench
async def test_what_cannot_be_stopped_as_the_link_is_lost_is_said(bench, tmp_path, asked):
    bench.biscuit.answers = documented_answers()
    runner, running = await scanning(bench, tmp_path)
    await bench.biscuit.drop_link()
    await until(lambda: runner.link.state is LinkState.RECONNECTING)
    if asked == "connect to another":
        runner._stops_for = "AA:BB:CC:00:00:99"  # as if what runs were running there
    sent = len(bench.biscuit.commands)
    await runner.submit_command({"command": asked.split()[0], "address": ADDRESS})
    ended = LinkState.DISCONNECTED if asked == "disconnect" else LinkState.CONNECTED
    await until(lambda: runner.link.state is ended)
    if asked == "connect":  # it can be stopped now, and is
        await until(lambda: not runner.stops)
        assert "CMD:stopscan:" in bench.biscuit.commands[sent:]
        assert runner.last_error == ""
    else:
        await until(lambda: runner.last_error == STOP_NOT_CONFIRMED)
        assert "CMD:stopscan:" not in bench.biscuit.commands[sent:]
        assert bool(runner.stops) is (asked == "disconnect")
    runner.stop()
    assert await running == 0


@on_the_bench
async def test_a_link_lost_while_it_is_let_go_is_not_restored(bench, tmp_path):
    bench.biscuit.answers = documented_answers()
    runner, running = await scanning(bench, tmp_path)
    bench.biscuit.silent = True
    sent = len(bench.biscuit.commands)
    await runner.submit_command({"command": "disconnect"})
    await until(lambda: "CMD:stopscan:" in bench.biscuit.commands[sent:])
    await bench.biscuit.drop_link()
    await until(lambda: runner.last_error == STOP_NOT_CONFIRMED)
    await asyncio.sleep(0.2)
    assert (runner.link.state, runner.link.address) == (LinkState.DISCONNECTED, "")
    assert (runner.connected, runner.last_error) == ("", STOP_NOT_CONFIRMED)
    runner.stop()
    assert await running == 0


@on_the_bench
async def test_a_stop_just_before_the_disconnect_is_waited_for_too(bench, tmp_path):
    bench.biscuit.answers = documented_answers()
    runner, running = await scanning(bench, tmp_path)
    bench.biscuit.silent = True
    await runner.submit_command({"command": "stop_scan"})
    await runner.submit_command({"command": "disconnect"})
    await until(lambda: runner.last_error == STOP_NOT_CONFIRMED)
    runner.stop()
    assert await running == 0


@on_the_bench
async def test_a_released_biscuit_goes_on(bench, tmp_path):
    bench.biscuit.answers = documented_answers()
    runner, running = await scanning(bench, tmp_path)
    sent = len(bench.biscuit.commands)
    await runner.submit_command({"command": "release"})
    await until(lambda: not bench.biscuit.connected)
    runner.stop()
    assert await running == 0
    assert bench.biscuit.commands[sent:] == []
    assert runner.last_error == ""


@on_the_bench
async def test_a_released_biscuit_can_be_used_by_somebody_else(bench, tmp_path):
    runner = bridge(tmp_path)
    running = asyncio.create_task(runner.run())
    await runner.submit_command({"command": "release"})
    await runner.submit_command({"command": "connect", "address": ADDRESS})
    await runner.submit_command({"command": "release"})
    await until(lambda: runner.link.state is LinkState.PENDING)
    results = [c[1] for c in runner.pub.calls if c[0] == "publish_command_result"]
    assert results == [
        {"ok": False, "command": "release", "error": "not_connected"},
        {"ok": True, "command": "connect", "address": ADDRESS},
        {"ok": True, "command": "release", "seconds": 600},
    ]
    assert runner.state_snapshot()["link"] == {
        "state": "pending",
        "address": ADDRESS,
        "released_for": 600,
        "restores": True,
    }
    phone = device("phone", OTHER_ADDRESS, bench.radio.link)
    await phone.power_on()
    await phone.connect(ADDRESS)
    assert bench.biscuit.connected
    runner.stop()
    assert await running == 0


@on_the_bench
async def test_a_connect_waits_for_a_search_that_is_going_on(bench, tmp_path):
    """The bridge searches by itself every so often; BlueZ refuses a second search."""
    runner = bridge(tmp_path)
    running = asyncio.create_task(runner.run())
    await until(lambda: bench.radio.searching)
    await runner.submit_command({"command": "connect", "address": ADDRESS})
    await until(lambda: runner.connected or runner.last_error)
    assert (runner.connected, runner.last_error) == (ADDRESS, "")
    runner.stop()
    assert await running == 0


@on_the_bench
async def test_the_bridge_stops_in_the_middle_of_an_attempt(bench, tmp_path):
    runner = bridge(tmp_path)
    running = asyncio.create_task(runner.run())
    await runner.submit_command({"command": "connect", "address": ADDRESS})
    await until(lambda: runner.connected)
    await bench.biscuit.drop_link()
    await until(lambda: bench.radio.searching and runner.link.state is LinkState.RECONNECTING)
    runner.stop()
    assert await running == 0
    assert not bench.radio.searching  # it waited for that
    assert not bench.radio.held and not bench.biscuit.connected
    # It is still wanted, so the next start goes back to it.
    again = bridge(tmp_path)
    running = asyncio.create_task(again.run())
    await until(lambda: again.connected == ADDRESS)
    again.stop()
    assert await running == 0


@on_the_bench
async def test_a_hundred_losses_leave_nothing_behind(bench, tmp_path):
    runner = bridge(tmp_path)
    running = asyncio.create_task(runner.run())
    await until(lambda: runner.devices)  # the first search is over
    await runner.submit_command({"command": "connect", "address": ADDRESS})
    await until(lambda: runner.connected)
    bench.radio.quick = True
    tasks = len(asyncio.all_tasks())
    for _ in range(100):
        runner.link._connected_at -= link.SOUND_AFTER  # it stood for a while
        await bench.biscuit.drop_link()
        await until(lambda: runner.link.state is LinkState.RECONNECTING)
        await until(lambda: runner.connected)
        assert len(bench.radio.held) <= 2  # the new one, and the old one being let go
    await until(lambda: len(bench.radio.held) == 1)
    await until(lambda: len(asyncio.all_tasks()) <= tasks)
    runner.stop()
    assert await running == 0
    assert not bench.radio.held
