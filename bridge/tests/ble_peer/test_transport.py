"""The bridge's Bluetooth client against a simulated Biscuit."""

from __future__ import annotations

import asyncio
import inspect
from functools import wraps

import pytest
from bleak.exc import BleakError
from bumble.device import Peer

from biscuit_bridge import ble_transport
from biscuit_bridge.ble_transport import (
    BLUETOOTH_FAILED,
    DEVICE_NOT_FOUND,
    BiscuitBleClient,
    BluetoothError,
    discover,
)
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.runner import LINK_LOST, Runner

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

    def client(self, address: str = ADDRESS) -> BiscuitBleClient:
        return BiscuitBleClient(address, self.lines.append)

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
    await until(lambda: not bench.biscuit.connected)
    await bench.connected()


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
    with pytest.raises(BleakError):
        await client.send(longest + "aaa")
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
    with pytest.raises(RuntimeError, match="not connected"):
        await client.send("CMD:stopscan:")
    with pytest.raises(RuntimeError, match="not connected"):
        await client.read_status()
    await client.disconnect()


@on_the_bench
async def test_a_link_lost_during_an_operation_ends_it(bench):
    client = await bench.connected()
    bench.biscuit.silent = True
    reading = asyncio.ensure_future(client.read_status())
    await asyncio.sleep(0.05)
    assert not reading.done()
    await bench.biscuit.drop_link()
    with pytest.raises(BleakError):
        await reading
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


@on_the_bench
async def test_find_connect_scan_and_stop(bench, tmp_path):
    bench.biscuit.answers = documented_answers()
    cfg = BridgeConfig()
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    cfg.ble.discover_timeout = SEARCH_SECONDS
    cfg.privacy.mac_hash_key = b"k" * 32
    runner = Runner(cfg, Published())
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

    await bench.biscuit.drop_link()
    await until(lambda: not bench.biscuit.connected)
    await carry_out(command="start_bt_scan")
    await until(lambda: runner.last_error == LINK_LOST)
    assert runner.connected == ""

    runner.stop()
    assert await running == 0
