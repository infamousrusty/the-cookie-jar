"""Boards behind Home Assistant (ADR-0070): the app's own code on one side, a stand-in for
the board's Bluetooth or serial port on the other, and a real Home Assistant between them.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types
from contextlib import suppress
from dataclasses import replace
from unittest.mock import patch

import pytest
from boards.bluetooth import GhostBridge, Nordic
from boards.firmwares import Bruce, GhostEsp
from fakes import ADDRESS, Scanner
from harness import MockConfigEntry
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from on_record import on_record
from test_websocket import add_entry, call

from biscuit_bridge import ha_devices
from biscuit_bridge.adapters import RECOGNISED
from biscuit_bridge.adapters.ghostesp import GhostEspAdapter
from biscuit_bridge.ha_devices import HaDevicesError
from biscuit_bridge.nearby import Reach
from biscuit_bridge.nearby import boards as nearby_boards
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.bus import EventBus
from biscuit_bridge.platform.finder import Outcome, find, text_adapters
from biscuit_bridge.platform.registry import Endpoint
from biscuit_bridge.platform.session import Phase, Session
from biscuit_bridge.routes import line_transport
from biscuit_bridge.supervisor import Access
from biscuit_bridge.transports.lines import LineTransport
from biscuit_bridge.transports.link import LinkLost
from custom_components.the_cookie_jar import boards as relay
from custom_components.the_cookie_jar.const import DOMAIN
from custom_components.the_cookie_jar.diagnostics import async_get_config_entry_diagnostics

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

LOADED = ConfigEntryState.LOADED
BOARD = "02:00:00:00:00:01"
OTHER = "02:00:00:00:00:02"
OPEN = f"{DOMAIN}/board/open"
SEND = f"{DOMAIN}/board/send"
TO_BRUCE = {"address": BOARD, "console": "nus"}


async def until(seen, seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while not seen():
            await asyncio.sleep(0.005)


class Air:
    """The boards within reach, by address, and the connections that were made to them."""

    def __init__(self) -> None:
        self.boards: dict[str, tuple[type[Nordic], object]] = {}
        self.connections: list[Nordic] = []
        self.hold: asyncio.Event | None = None
        self.mtu = 64

    async def establish(self, _cls, _device, address, disconnected_callback=None, **_kwargs):
        if self.hold is not None:
            await self.hold.wait()
        if address not in self.boards:
            raise OSError(f"nothing at {address}")
        kind, board = self.boards[address]
        self.connections.append(kind(board, disconnected_callback, self.mtu))
        return self.connections[-1]


@pytest.fixture
async def air(hass, link):
    """One Biscuit is set up, which is what loads the integration. The rest is boards."""
    entry = await add_entry(hass)
    air = Air()
    with patch("bleak_retry_connector.establish_connection", air.establish):
        yield air
        for connection in air.connections:
            await connection.disconnect()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def records(hass, command: str) -> list[dict]:
    return [record for record in on_record(hass) if record["command"] == command]


# -- the app's code, through Home Assistant, to a board -------------------------


@pytest.mark.parametrize(
    ("kind", "board", "console", "firmware"),
    [(Nordic, Bruce(), "nus", "Bruce"), (GhostBridge, GhostEsp(), "ghostesp", "GhostESP")],
    ids=["bruce", "ghostesp"],
)
@pytest.mark.parametrize("mtu", [23, 247])
async def test_the_app_finds_out_who_is_there(air, app_boards, kind, board, console, firmware, mtu):
    air.boards[BOARD] = (kind, board)
    air.mtu = mtu
    where = Endpoint("ha_bluetooth", f"{console}@{BOARD}")
    finding = await find(
        lambda: line_transport(where, app_boards),
        text_adapters(RECOGNISED),
        banner=0.05,
        answer=0.5,
    )
    assert finding.outcome is Outcome.FOUND
    assert finding.info.firmware == firmware
    await until(lambda: not air.connections[-1].connected)  # and lets go of it


async def test_a_board_scans_through_a_proxy_and_comes_back_after_a_loss(
    hass, air, app_boards, tmp_path
):
    board = GhostEsp()
    air.boards[BOARD] = (GhostBridge, board)
    bus, device = EventBus(), ids.new_device_id()
    heard = bus.subscribe("test", maxsize=1000)
    session = Session(
        device_id=device,
        adapter=GhostEspAdapter(),
        transport=line_transport(Endpoint("ha_bluetooth", f"ghostesp@{BOARD}"), app_boards),
        bus=bus,
        tick=0.01,
    )
    running = asyncio.create_task(session.run())
    try:
        await until(lambda: session.phase is Phase.READY)
        await session.send("ble.scan", {})
        await until(lambda: board.running == "ble")
        board.hears_bluetooth("02:00:00:00:00:99", b"Example", -50)
        seen = []

        def observed() -> bool:
            while not heard.queue.empty():
                seen.append(heard.queue.get_nowait())
            return any(e.type == "observation" for e in seen)

        await until(observed)

        board.restart()
        air.connections[-1].drop()
        await until(lambda: len(air.connections) == 2 and session.phase is Phase.READY)
    finally:
        running.cancel()
        with suppress(asyncio.CancelledError):
            await running
    await until(lambda: not air.connections[-1].connected)
    opened = records(hass, "board.open")
    assert {(r["event"], r["device"], r["detail"]) for r in opened} >= {
        ("attempt", BOARD, "ghostesp"),
        ("sent", BOARD, ""),
    }


async def test_what_home_assistant_hears_is_what_the_app_suggests(hass, air, app_boards):
    def service_info(address: str, name: str, service: str, connectable: bool):
        return bluetooth.BluetoothServiceInfoBleak(
            name=name,
            address=address,
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=[service],
            source="local",
            device=None,
            advertisement=None,
            connectable=connectable,
            time=0.0,
            tx_power=None,
        )

    def register(_hass, callback, _matcher, _mode):
        change = bluetooth.BluetoothChange.ADVERTISEMENT
        callback(service_info(BOARD, "Bruce", Nordic.SERVICE, True), change)
        callback(service_info(OTHER, "GhostESP Bridge", GhostBridge.SERVICE, False), change)
        return lambda: None

    from homeassistant.components.bluetooth import websocket_api

    with patch.object(websocket_api, "async_register_callback", register):
        found = nearby_boards(await app_boards.heard(0.2))
    assert [(b.address, b.looks_like, b.console, b.reach) for b in found] == [
        (BOARD, "bruce", "nus", Reach.READY),
        (OTHER, "ghostesp", "ghostesp", Reach.NO_CONNECTIONS),
    ]


# -- what the integration refuses -------------------------------------------------


@pytest.mark.parametrize(
    "line", ["attack -t deauth", "scanall; attack", "wdstream start -ble\nstop", "x" * 251]
)
async def test_a_line_that_is_not_on_the_list_goes_nowhere(hass, hass_ws_client, air, line):
    board = Bruce()
    air.boards[BOARD] = (Nordic, board)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": OPEN, "to": TO_BRUCE})
    assert (await client.receive_json())["result"] == {"open": True}
    await client.send_json({"id": 2, "type": SEND, "link": 1, "line": line})
    answer = await client.receive_json()
    assert not answer["success"]
    assert board.received == []
    if len(line) <= 250:
        assert answer["error"] == {"code": "command_refused", "message": "not_allowed"}
        [refused] = records(hass, "board.send")
        assert (refused["event"], refused["device"]) == ("refused", BOARD)
        assert line not in json.dumps(refused)


async def test_a_link_belongs_to_the_connection_that_opened_it(hass, hass_ws_client, air):
    air.boards[BOARD] = (Nordic, Bruce())
    one, two = await hass_ws_client(hass), await hass_ws_client(hass)
    await one.send_json({"id": 1, "type": OPEN, "to": TO_BRUCE})
    assert (await one.receive_json())["success"]
    answer = await call(two, type=SEND, link=1, line="info")
    assert answer["error"]["message"] == "unknown_link"
    assert (await call(two, type=OPEN, to=TO_BRUCE))["error"]["message"] == "in_use"
    # The connection goes, and so does the link.
    await one.close()
    await until(lambda: not air.connections[0].connected)
    await hass.async_block_till_done()
    assert (await call(two, type=OPEN, to=TO_BRUCE))["success"]


async def test_ending_the_subscription_closes_the_link(hass, hass_ws_client, air):
    air.boards[BOARD] = (Nordic, Bruce())
    client = await hass_ws_client(hass)
    await client.send_json({"id": 5, "type": OPEN, "to": TO_BRUCE})
    assert (await client.receive_json())["success"]
    await client.send_json({"id": 6, "type": "unsubscribe_events", "subscription": 5})
    assert (await client.receive_json())["success"]
    await until(lambda: not air.connections[0].connected)
    await client.send_json({"id": 7, "type": SEND, "link": 5, "line": "info"})
    assert (await client.receive_json())["error"]["message"] == "unknown_link"


async def test_a_biscuit_and_too_many_are_refused(hass, hass_ws_client, air):
    client = await hass_ws_client(hass)
    to_biscuit = {"address": ADDRESS, "console": "nus"}
    assert (await call(client, type=OPEN, to=to_biscuit))["error"]["message"] == "in_use"
    for i in range(relay.MAX_LINKS):
        address = f"02:00:00:00:01:{i:02X}"
        air.boards[address] = (Nordic, Bruce())
        to = {"address": address, "console": "nus"}
        assert (await call(client, type=OPEN, to=to))["success"]
    air.boards[BOARD] = (Nordic, Bruce())
    assert (await call(client, type=OPEN, to=TO_BRUCE))["error"]["message"] == "in_use"


@pytest.mark.parametrize(
    "to",
    [
        {"address": BOARD},
        {"address": "aa:00:00:00:00:01", "console": "nus"},
        {"address": BOARD, "console": "biscuit"},
        {"address": BOARD, "console": "nus", "port": "esphome-hass://esphome/x?port_name=y"},
        {"port": "/dev/ttyUSB0"},
        {"port": "socket://192.168.1.1:23"},
        {"port": "esphome-hass://esphome/x y"},
    ],
)
async def test_an_address_that_is_none_is_refused(hass, hass_ws_client, air, to):
    answer = await call(await hass_ws_client(hass), type=OPEN, to=to)
    assert answer["error"]["code"] == "invalid_format"
    assert air.connections == []


async def test_only_an_administrator_opens_a_link(
    hass, hass_ws_client, hass_read_only_access_token, hass_read_only_user, hass_admin_user, air
):
    air.boards[BOARD] = (Nordic, Bruce())
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    assert (await call(reader, type=OPEN, to=TO_BRUCE))["error"]["code"] == "unauthorized"
    assert (await call(reader, type=SEND, link=1, line="info"))["error"]["code"] == "unauthorized"
    # The app names the person who asked, who has to be one as well.
    client = await hass_ws_client(hass)
    with patch.object(hass_admin_user, "system_generated", True):
        named = await call(client, type=OPEN, to=TO_BRUCE, user=hass_read_only_user.id)
        assert named["error"] == {"code": "command_refused", "message": "admin_required"}
    assert air.connections == []


# -- when it does not go well ------------------------------------------------------


async def test_why_a_board_cannot_be_reached(hass, hass_ws_client, link, air):
    client = await hass_ws_client(hass)
    answer = await call(client, type=OPEN, to=TO_BRUCE)
    assert answer["error"] == {"code": "unreachable", "message": "connect_failed"}
    link.reachable = False
    answer = await call(client, type=OPEN, to=TO_BRUCE)
    assert answer["error"]["message"] == "not_seen"
    link.passive_scanners = [Scanner("AA:BB:CC:00:11:22", "passive")]
    answer = await call(client, type=OPEN, to=TO_BRUCE)
    assert answer["error"]["message"] == "passive_only"
    ends = {r["detail"] for r in records(hass, "board.open") if r["event"] == "failed"}
    assert ends == {"connect_failed", "not_seen", "passive_only"}


async def test_a_link_nobody_waits_for_any_more_is_closed_once_it_is_there(
    hass, hass_ws_client, air
):
    air.boards[BOARD] = (Nordic, Bruce())
    air.hold = asyncio.Event()
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": OPEN, "to": TO_BRUCE})
    links = hass.data
    await until(lambda: relay._LINKS in links and links[relay._LINKS].targets)
    await client.close()
    await asyncio.sleep(0.05)
    air.hold.set()
    await until(lambda: air.connections and not air.connections[0].connected)
    await hass.async_block_till_done()
    assert not links[relay._LINKS].targets
    assert not links[relay._LINKS].open


async def test_the_app_is_told_when_the_board_behind_the_bridge_is_missing(air, app_boards):
    class Unwired(GhostBridge):
        wired = False

    air.boards[BOARD] = (Unwired, GhostEsp())
    transport = LineTransport(app_boards.bluetooth(BOARD, "ghostesp"), name="x")
    await transport.open()
    with pytest.raises(LinkLost):
        await transport.write_line(b"\nversion\n", 5)
    assert not transport.health().open
    await transport.close()


async def test_a_bridge_that_never_says_it_handed_over_holds_nothing_up(
    hass, hass_ws_client, air, monkeypatch
):
    class Quiet(GhostBridge):
        answers = False

        def typed(self, data: bytes) -> None:
            self._busy = False
            super().typed(data)

    monkeypatch.setattr(relay, "HAND_OVER_TIMEOUT", 0.05)
    board = GhostEsp()
    air.boards[BOARD] = (Quiet, board)
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": OPEN, "to": {"address": BOARD, "console": "ghostesp"}})
    await client.receive_json()
    for number, line in enumerate(("", "version", "wdstream status"), 2):
        await client.send_json({"id": number, "type": SEND, "link": 1, "line": line})
    await until(lambda: board.received == ["version", "wdstream status"])


async def test_a_write_that_fails_is_reported(hass, hass_ws_client, air):
    air.boards[BOARD] = (Nordic, Bruce())
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": OPEN, "to": TO_BRUCE})
    await client.receive_json()
    air.connections[0].connected = False
    await client.send_json({"id": 2, "type": SEND, "link": 1, "line": "info"})
    answer = await client.receive_json()
    assert answer["error"] == {"code": "unreachable", "message": "send_failed"}


# -- serial ports of ESPHome devices ---------------------------------------------------


PORT = "esphome-hass://esphome/0123?port_name=board"


class Wire:
    """``serialx.open_serial_connection``, with a board at the other end."""

    def __init__(self, board) -> None:
        self.board = board
        self.asked: list[tuple[str, int]] = []
        self.reader = asyncio.StreamReader()
        self.closed = False

    async def open_serial_connection(self, url: str, *, baudrate: int):
        self.asked.append((url, baudrate))
        return self.reader, self

    def write(self, data: bytes) -> None:
        self.board.write(data)
        while self.board.in_waiting:
            self.reader.feed_data(self.board.read(48))

    async def drain(self) -> None: ...

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None: ...


async def test_a_serial_port_of_an_esphome_device(air, app_boards):
    wire = Wire(GhostEsp())
    module = types.SimpleNamespace(open_serial_connection=wire.open_serial_connection)
    with patch.dict(sys.modules, {"serialx": module}):
        where = Endpoint("ha_serial", PORT)
        finding = await find(
            lambda: line_transport(where, app_boards), text_adapters(RECOGNISED), banner=0.05
        )
        assert finding.outcome is Outcome.FOUND
        assert finding.info.firmware == "GhostESP"
        assert wire.asked == [(PORT, 115200)]
        await until(lambda: wire.closed)

        gone = Wire(GhostEsp())
        module.open_serial_connection = gone.open_serial_connection
        link = await app_boards.serial(PORT)()
        gone.reader.feed_data(b"last words\n")
        gone.reader.feed_eof()
        assert await link.read() == b"last words\n"
        with pytest.raises(LinkLost, match="gone"):
            await link.read()
        await link.close()


async def test_a_home_assistant_without_serial_ports_says_so(air, app_boards):
    with patch.dict(sys.modules, {"serialx": None}), pytest.raises(LinkLost, match="too_old"):
        await app_boards.serial(PORT)()


async def test_the_app_learns_that_its_token_is_refused(air, app_boards):
    [way] = app_boards._access.ways
    app_boards._access = Access(replace(way, token="wrong"))
    with pytest.raises(LinkLost, match="ha_unauthorized"):
        await app_boards.bluetooth(BOARD, "nus")()
    with pytest.raises(HaDevicesError):
        await app_boards.heard(0.1)


# -- without a Biscuit (what loads the integration then) ------------------------------


@pytest.fixture
async def only_boards(hass, app_client, link):
    """A Home Assistant with the integration in place and no Biscuit; its set-up as the app
    reaches it, less the Supervisor's part of the address."""
    assert await async_setup_component(hass, "config", {})
    with patch.object(ha_devices, "FLOW_PATH", ha_devices.FLOW_PATH.removeprefix("/core")):
        yield app_client


async def test_the_app_has_it_loaded_where_nobody_has_a_biscuit(hass, only_boards, app_boards):
    air = Air()
    air.boards[BOARD] = (Nordic, Bruce())
    with patch("bleak_retry_connector.establish_connection", air.establish):
        with pytest.raises(LinkLost, match="integration_missing"):
            await app_boards.bluetooth(BOARD, "nus")()
        await only_boards.load_for_boards()
        await only_boards.load_for_boards()  # it is there now
        opened = await app_boards.bluetooth(BOARD, "nus")()
        await opened.close()
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert (entry.title, dict(entry.data), entry.state) == ("Other boards", {}, LOADED)
    assert not dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    # It is no Biscuit, neither for the list nor for the step that comes next.
    assert (await only_boards.devices(), await only_boards.added()) == ([], 0)
    assert await async_get_config_entry_diagnostics(hass, entry) == {
        "entry": {"state": "loaded", "version": 1}
    }
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_biscuit_loads_it_too_and_is_counted(hass, only_boards):
    await add_entry(hass)
    await only_boards.load_for_boards()
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert await only_boards.added() == 1


async def test_an_entry_that_was_disabled_is_left_alone(hass, only_boards):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id="boards",
        title="Other boards",
        disabled_by=ConfigEntryDisabler.USER,
    ).add_to_hass(hass)
    await only_boards.load_for_boards()
    [entry] = hass.config_entries.async_entries(DOMAIN)
    assert entry.state is not LOADED


async def test_an_integration_that_does_not_know_the_choice_is_not_left_asking(hass, only_boards):
    with (
        patch.object(ha_devices, "_ONLY_BOARDS", ADDRESS),  # taken for a Biscuit, as before
        pytest.raises(HaDevicesError, match="integration_outdated"),
    ):
        await only_boards.load_for_boards()
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
