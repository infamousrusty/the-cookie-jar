"""A host without usable Bluetooth: one set-up finding, back-off, clean failures.

Home Assistant in a virtual machine often has no Bluetooth adapter, and a
Biscuit reached through ESPHome Bluetooth proxies does not need one. Before
alpha.6 the BLE transport logged a warning every 30 seconds and a full
traceback for every discover or connect command. These tests pin what replaced
that: a ``BLE-01`` finding on the Set-up card, discovery that backs off and
logs once per cause, and a command reply that carries a short code only.
"""

from __future__ import annotations

import asyncio
import logging
from typing import ClassVar

import pytest
from bleak.exc import (
    BleakBluetoothNotAvailableError,
    BleakDBusError,
    BleakDeviceNotFoundError,
)
from bleak.exc import BleakBluetoothNotAvailableReason as Reason

from biscuit_bridge import ble_transport
from biscuit_bridge import runner as runner_module
from biscuit_bridge.ble_transport import (
    BLUETOOTH_FAILED,
    BLUETOOTH_UNAVAILABLE,
    CONNECT_TIMEOUT,
    DEVICE_NOT_FOUND,
    NO_ADAPTER,
    BluetoothError,
    bluetooth_error,
)
from biscuit_bridge.config import BridgeConfig
from biscuit_bridge.runner import (
    BLUETOOTH_NOT_USABLE,
    DISCOVERY_BACKOFF_MAX,
    INTERNAL_ERROR,
    LINK_LOST,
    Runner,
)

ADDRESS = "AA:BB:CC:DD:EE:01"
NO_ADAPTER_FOUND = BleakBluetoothNotAvailableError(
    "No Bluetooth adapters found.", Reason.NO_BLUETOOTH
)


# -- classifying what bleak raises ---------------------------------------------


@pytest.mark.parametrize(
    ("exc", "code", "about_host"),
    [
        *(
            (BleakBluetoothNotAvailableError("whatever it says", reason), code, True)
            for reason, code in {
                Reason.NO_BLUETOOTH: NO_ADAPTER,
                Reason.NO_BLE_CENTRAL_ROLE: NO_ADAPTER,
                Reason.POWERED_OFF: BLUETOOTH_UNAVAILABLE,
                Reason.DENIED_BY_SYSTEM: BLUETOOTH_UNAVAILABLE,
                Reason.UNKNOWN: BLUETOOTH_UNAVAILABLE,
            }.items()
        ),
        (
            BleakDBusError("org.bluez.Error.NotReady", ["Resource Not Ready"]),
            BLUETOOTH_UNAVAILABLE,
            True,
        ),
        (
            BleakDBusError("org.freedesktop.DBus.Error.ServiceUnknown", ["org.bluez"]),
            BLUETOOTH_UNAVAILABLE,
            True,
        ),
        (
            BleakDBusError("org.bluez.Error.Failed", ["le-connection-abort"]),
            BLUETOOTH_FAILED,
            False,
        ),
        (FileNotFoundError(2, "No such file or directory"), BLUETOOTH_UNAVAILABLE, True),
        (ConnectionRefusedError(111, "Connection refused"), BLUETOOTH_UNAVAILABLE, True),
        (
            BleakDeviceNotFoundError(ADDRESS, f"Device with address {ADDRESS} was not found."),
            DEVICE_NOT_FOUND,
            False,
        ),
        (TimeoutError(), CONNECT_TIMEOUT, False),
        (ble_transport.BleakError("failed to write"), BLUETOOTH_FAILED, False),
    ],
)
def test_bleak_failures_become_short_fixed_codes(exc, code, about_host):
    error = bluetooth_error(exc)
    assert error.code == code
    assert error.about_host is about_host


class _Scanner:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    async def discover(self, **_kwargs):
        raise self._exc


def test_discover_raises_a_bluetooth_error_on_a_host_without_an_adapter(monkeypatch):
    monkeypatch.setattr(ble_transport, "BleakClient", object)
    monkeypatch.setattr(
        ble_transport,
        "BleakScanner",
        _Scanner(NO_ADAPTER_FOUND),
    )
    with pytest.raises(BluetoothError) as raised:
        asyncio.run(ble_transport.discover(0.1))
    assert raised.value.code == NO_ADAPTER
    # The original stays attached for the local log.
    assert isinstance(raised.value.__cause__, ble_transport.BleakError)


class _FailingBleakClient:
    """A bleak client whose connect fails as bleak's does."""

    exc: BaseException = BleakDeviceNotFoundError(
        ADDRESS, f"Device with address {ADDRESS} was not found."
    )

    def __init__(self, address, timeout, disconnected_callback):
        self.address = address
        self.is_connected = False

    async def connect(self):
        raise self.exc


def test_connect_raises_a_bluetooth_error_that_keeps_the_address_out_of_the_code(monkeypatch):
    monkeypatch.setattr(ble_transport, "BleakClient", _FailingBleakClient)
    client = ble_transport.BiscuitBleClient(ADDRESS, on_line=lambda _line: None)
    with pytest.raises(BluetoothError) as raised:
        asyncio.run(client.connect())
    assert raised.value.code == DEVICE_NOT_FOUND
    assert ADDRESS not in raised.value.code


class _DyingBleakClient:
    """Connected, on a host whose Bluetooth service goes away."""

    def __init__(self, address, timeout, disconnected_callback):
        self.is_connected = True

    async def connect(self):
        return None

    async def start_notify(self, _characteristic, _callback):
        return None

    async def write_gatt_char(self, _characteristic, data, response):
        if not data.startswith(b"TIME:"):
            raise EOFError

    async def stop_notify(self, _characteristic):
        raise EOFError

    async def disconnect(self):
        raise EOFError


def test_a_host_whose_bluetooth_goes_away_during_a_command(monkeypatch, caplog):
    monkeypatch.setattr(ble_transport, "BleakClient", _DyingBleakClient)
    monkeypatch.setattr(ble_transport, "SETTLE_SECONDS", 0)

    async def scenario():
        client = ble_transport.BiscuitBleClient(ADDRESS, on_line=lambda _line: None)
        await client.connect()
        with pytest.raises(BluetoothError) as raised:
            await client.send("CMD:stopscan:")
        assert raised.value.code == BLUETOOTH_UNAVAILABLE
        await client.disconnect()  # says so, and is done with it all the same
        assert not client.is_connected

    asyncio.run(scenario())
    assert "was not released cleanly: bluetooth_unavailable" in caplog.text


# -- the runner ----------------------------------------------------------------


class _Publisher:
    def __init__(self) -> None:
        self.findings: tuple = ()
        self.is_connected = False
        self.profile = ""
        self.tier = ""
        self.shared_account = False
        self.results: list[dict] = []
        self.devices: list[list[dict]] = []

    def publish_command_result(self, result: dict) -> None:
        self.results.append(result)

    def publish_devices(self, devices: list[dict]) -> None:
        self.devices.append(devices)

    def __getattr__(self, name):
        return lambda *_args, **_kwargs: None


def _runner(tmp_path) -> tuple[Runner, _Publisher]:
    cfg = BridgeConfig()
    cfg.legal.acceptance_log = str(tmp_path / "acceptance.jsonl")
    cfg.attacks.audit_log = str(tmp_path / "audit.jsonl")
    publisher = _Publisher()
    return Runner(cfg, publisher), publisher  # type: ignore[arg-type]


def _discovery_rounds(monkeypatch, runner: Runner, outcomes: list) -> list[float]:
    """Run the discovery loop over ``outcomes``; return the sleeps it chose."""
    pending = list(outcomes)
    sleeps: list[float] = []

    async def fake_discover(_timeout):
        outcome = pending.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if not pending:
            runner._stop.set()

    monkeypatch.setattr(runner_module, "discover", fake_discover)
    monkeypatch.setattr(runner_module.asyncio, "sleep", fake_sleep)
    asyncio.run(runner._discovery_loop())
    return sleeps


def _no_adapter() -> BluetoothError:
    return BluetoothError(NO_ADAPTER, "No Bluetooth adapters found.")


def test_no_adapter_is_one_finding_and_two_log_lines_however_long_it_lasts(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.runner")
    runner, _ = _runner(tmp_path)
    sleeps = _discovery_rounds(monkeypatch, runner, [_no_adapter() for _ in range(8)])

    # Backs off from the configured interval, doubling, up to the ceiling.
    assert sleeps == [60.0, 120.0, 240.0, 480.0, 900.0, 900.0, 900.0, 900.0]
    assert DISCOVERY_BACKOFF_MAX == 900.0
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 2
    assert warnings[0].getMessage().startswith(f"set-up needed [{BLUETOOTH_NOT_USABLE}] ")
    assert "Bluetooth discovery failed (no_bluetooth_adapter" in warnings[1].getMessage()
    # No traceback anywhere.
    assert all(r.exc_info is None for r in caplog.records)

    setup = runner.state_snapshot()["setup"]
    assert [f["code"] for f in setup] == ["BLE-01"]
    assert setup[0]["rechecked"] is True
    assert "no Bluetooth adapter" in setup[0]["problem"]
    assert "through Home Assistant" in setup[0]["fix"]
    assert runner.last_error == "discover: no_bluetooth_adapter"


def test_discovery_that_works_again_clears_the_finding_and_the_back_off(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.runner")
    runner, publisher = _runner(tmp_path)
    found = [ble_transport.DiscoveredDevice(ADDRESS, "Biscuit", -60)]
    sleeps = _discovery_rounds(monkeypatch, runner, [_no_adapter(), _no_adapter(), found])
    assert sleeps == [60.0, 120.0, 30.0]
    assert runner.state_snapshot()["setup"] == []
    assert publisher.devices == [[found[0].as_dict()]]
    # The failure is over, so it is not left standing as the last error.
    assert runner.last_error == ""
    messages = [r.getMessage() for r in caplog.records]
    assert "Bluetooth discovery works again" in messages
    assert any("set-up finding BLE-01 cleared" in m for m in messages)


def test_a_new_cause_is_logged_again(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="biscuit_bridge.runner")
    runner, _ = _runner(tmp_path)
    off = BluetoothError(BLUETOOTH_UNAVAILABLE, "[org.bluez.Error.NotReady] Resource Not Ready")
    _discovery_rounds(monkeypatch, runner, [_no_adapter(), _no_adapter(), off, off])
    failures = [r.getMessage() for r in caplog.records if "discovery failed" in r.getMessage()]
    assert len(failures) == 2 and "bluetooth_unavailable" in failures[1]
    # The finding follows the cause.
    assert "cannot be used" in runner.state_snapshot()["setup"][0]["problem"]


def test_an_unexpected_discovery_fault_backs_off_without_a_finding(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="biscuit_bridge.runner")
    runner, _ = _runner(tmp_path)
    sleeps = _discovery_rounds(monkeypatch, runner, [ValueError("odd"), ValueError("odd")])
    assert sleeps == [60.0, 120.0]
    assert len(caplog.records) == 1
    assert runner.state_snapshot()["setup"] == []


def _reset_by_another_program() -> BluetoothError:
    return BluetoothError(BLUETOOTH_FAILED, "[org.bluez.Error.Failed] No discovery started")


def test_one_interrupted_search_is_repeated_soon_and_shown_nowhere(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.runner")
    runner, _ = _runner(tmp_path)
    off = BluetoothError(BLUETOOTH_UNAVAILABLE, "No powered Bluetooth adapters found.")
    outcomes: list = []
    for index in range(20):
        outcomes += [[], _reset_by_another_program() if index % 5 else off]
    sleeps = _discovery_rounds(monkeypatch, runner, [*outcomes, []])
    assert sleeps == [30.0, 10.0] * 20 + [30.0]
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "was interrupted (bluetooth_unavailable" in caplog.records[0].getMessage()
    assert runner.state_snapshot()["setup"] == []
    assert runner.last_error == ""


def test_interruptions_are_logged_once_a_day_with_their_number(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="biscuit_bridge.runner")
    now = [1000.0]
    monkeypatch.setattr(runner_module.time, "monotonic", lambda: now[0])
    interrupted = runner_module._Interruptions()
    for _ in range(4):
        interrupted.add("bluetooth_failed", "")
    now[0] += runner_module.INTERRUPTIONS_LOGGED_EVERY
    interrupted.add("bluetooth_failed", "")
    assert ["; 1 since" in r.getMessage() for r in caplog.records] == [True, False]
    assert "; 4 since" in caplog.records[1].getMessage()


def test_a_second_failure_in_a_row_is_shown(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="biscuit_bridge.runner")
    runner, _ = _runner(tmp_path)
    off = BluetoothError(BLUETOOTH_UNAVAILABLE, "No powered Bluetooth adapters found.")
    sleeps = _discovery_rounds(monkeypatch, runner, [[], off, off, off])
    assert sleeps == [30.0, 10.0, 60.0, 120.0]
    assert [f["code"] for f in runner.state_snapshot()["setup"]] == ["BLE-01"]
    assert runner.last_error == "discover: bluetooth_unavailable"
    assert sum("discovery failed" in r.getMessage() for r in caplog.records) == 1


def _run_command(runner: Runner, payload: dict) -> None:
    async def go():
        task = asyncio.create_task(runner._command_loop())
        await runner.submit_command(payload)
        for _ in range(100):
            await asyncio.sleep(0)
            if runner.pub.results:  # type: ignore[attr-defined]
                break
        task.cancel()

    asyncio.run(go())


def test_a_discover_command_without_an_adapter_fails_cleanly(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.runner")
    runner, publisher = _runner(tmp_path)

    async def no_adapter(_timeout):
        raise _no_adapter()

    monkeypatch.setattr(runner_module, "discover", no_adapter)
    _run_command(runner, {"command": "discover"})
    assert publisher.results == [
        {"ok": False, "command": "discover", "error": "no_bluetooth_adapter"}
    ]
    assert all(r.exc_info is None for r in caplog.records)
    assert any(r.getMessage().startswith("discover command failed") for r in caplog.records)
    assert [f["code"] for f in runner.state_snapshot()["setup"]] == ["BLE-01"]


class _FailingClient:
    """Stands in for BiscuitBleClient: the device is not in range."""

    instances: ClassVar[list[_FailingClient]] = []

    def __init__(self, address, on_line, on_lost=None):
        self.address = address
        self.disconnected = False
        _FailingClient.instances.append(self)

    async def connect(self):
        raise BluetoothError(DEVICE_NOT_FOUND, f"Device with address {self.address} was not found.")

    async def disconnect(self):
        self.disconnected = True


def test_a_connect_to_a_device_out_of_range_replies_a_code_and_keeps_no_client(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG, logger="biscuit_bridge.runner")
    runner, publisher = _runner(tmp_path)
    _FailingClient.instances.clear()
    monkeypatch.setattr(runner_module, "BiscuitBleClient", _FailingClient)
    _run_command(runner, {"command": "connect", "address": ADDRESS})

    assert publisher.results == [{"ok": False, "command": "connect", "error": "device_not_found"}]
    # The device address is in the local log line, never in the MQTT reply.
    assert ADDRESS not in str(publisher.results)
    assert all(r.exc_info is None for r in caplog.records)
    # The half-open client was released and not kept.
    assert _FailingClient.instances[0].disconnected is True
    assert runner._ble is None and runner.connected == ""
    # One device out of range says nothing about the host.
    assert runner.state_snapshot()["setup"] == []


def test_a_search_that_works_takes_back_what_the_failed_one_said(tmp_path, monkeypatch):
    runner, publisher = _runner(tmp_path)
    outcomes: list = [_no_adapter(), [ble_transport.DiscoveredDevice(ADDRESS, "Biscuit", -60)]]

    async def next_outcome(_timeout):
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(runner_module, "discover", next_outcome)
    _run_command(runner, {"command": "discover"})
    assert runner.last_error == NO_ADAPTER
    assert [f["code"] for f in runner.state_snapshot()["setup"]] == ["BLE-01"]
    publisher.results.clear()
    _run_command(runner, {"command": "discover"})
    assert publisher.results[0]["ok"] is True
    assert runner.last_error == ""
    assert runner.state_snapshot()["setup"] == []


def test_a_search_that_works_does_not_hide_a_failed_connect(tmp_path, monkeypatch):
    """The Devices view shows why a connect failed; the next round must not wipe it."""
    runner, _ = _runner(tmp_path)
    monkeypatch.setattr(runner_module, "BiscuitBleClient", _FailingClient)
    _run_command(runner, {"command": "connect", "address": ADDRESS})
    assert runner.last_error == DEVICE_NOT_FOUND
    found = [ble_transport.DiscoveredDevice(ADDRESS, "Biscuit", -60)]
    _discovery_rounds(monkeypatch, runner, [found])
    assert runner.last_error == DEVICE_NOT_FOUND


def test_a_connect_that_works_clears_the_last_failure(tmp_path, monkeypatch):
    class Client(_FailingClient):
        async def connect(self):
            return None

    runner, publisher = _runner(tmp_path)
    monkeypatch.setattr(runner_module, "BiscuitBleClient", _FailingClient)
    _run_command(runner, {"command": "connect", "address": ADDRESS})
    assert runner.last_error == DEVICE_NOT_FOUND
    publisher.results.clear()
    monkeypatch.setattr(runner_module, "BiscuitBleClient", Client)
    _run_command(runner, {"command": "connect", "address": ADDRESS})
    assert runner.connected == ADDRESS
    assert runner.last_error == ""


def test_an_unexpected_fault_in_a_command_keeps_its_text_out_of_the_reply(
    tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.ERROR, logger="biscuit_bridge.runner")
    runner, publisher = _runner(tmp_path)

    async def broken(_timeout):
        raise RuntimeError(f"internal detail about {ADDRESS}")

    monkeypatch.setattr(runner_module, "discover", broken)
    _run_command(runner, {"command": "discover"})
    assert publisher.results == [{"ok": False, "command": "discover", "error": INTERNAL_ERROR}]
    # A defect keeps its traceback, in the local log.
    assert len(caplog.records) == 1 and caplog.records[0].exc_info is not None
    assert caplog.records[0].getMessage() == "discover command failed"


# -- a search never holds up the queue -------------------------------------------


class _SlowRadio:
    """``discover`` that goes on until it is told to finish."""

    def __init__(self) -> None:
        self.searches = 0
        self.finish = asyncio.Event()

    async def __call__(self, _timeout) -> list:
        self.searches += 1
        await self.finish.wait()
        return [ble_transport.DiscoveredDevice(ADDRESS, "Biscuit", -60)]


class _ConnectedClient:
    is_connected = True

    def __init__(self, address=ADDRESS, on_line=None, on_lost=None) -> None:
        self.sent: list[str] = []

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def send(self, command: str) -> None:
        self.sent.append(command)


async def _settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


def test_stop_does_not_wait_for_a_search(tmp_path, monkeypatch):
    """A search takes seconds, and a Stop can be there to end an attack."""
    runner, publisher = _runner(tmp_path)

    async def go():
        radio = _SlowRadio()
        monkeypatch.setattr(runner_module, "discover", radio)
        client = _ConnectedClient()
        runner._ble = client  # type: ignore[assignment]
        loop = asyncio.create_task(runner._command_loop())
        for _ in range(5):
            await runner.submit_command({"command": "discover"})
        await runner.submit_command({"command": "run", "key": "stopscan"})
        await _settle()
        # Sent although the search is still going on.
        assert not radio.finish.is_set()
        assert client.sent == ["CMD:stopscan:"]
        radio.finish.set()
        await _settle()
        loop.cancel()
        # Five requests during one search are one search, with one reply.
        assert radio.searches == 1
        assert [r for r in publisher.results if r["command"] == "discover"] == [
            {"ok": True, "command": "discover", "count": 1}
        ]
        assert [d.address for d in runner.devices] == [ADDRESS]

    asyncio.run(go())


def test_a_requested_search_shares_the_one_the_bridge_is_already_making(tmp_path, monkeypatch):
    runner, publisher = _runner(tmp_path)

    async def go():
        radio = _SlowRadio()
        monkeypatch.setattr(runner_module, "discover", radio)
        tasks = [
            asyncio.create_task(runner._discovery_loop()),
            asyncio.create_task(runner._command_loop()),
        ]
        await _settle()
        await runner.submit_command({"command": "discover"})
        await _settle()
        radio.finish.set()
        await _settle()
        for task in tasks:
            task.cancel()
        assert radio.searches == 1
        assert publisher.results == [{"ok": True, "command": "discover", "count": 1}]

    asyncio.run(go())


def test_a_connect_waits_for_the_search_asked_for_before_it(tmp_path, monkeypatch):
    """One adapter: the connect starts when that search has let go of it."""
    runner, _ = _runner(tmp_path)

    async def go():
        radio = _SlowRadio()
        monkeypatch.setattr(runner_module, "discover", radio)
        monkeypatch.setattr(runner_module, "BiscuitBleClient", _ConnectedClient)
        loop = asyncio.create_task(runner._command_loop())
        await runner.submit_command({"command": "discover"})
        await runner.submit_command({"command": "connect", "address": ADDRESS})
        await _settle()
        assert runner.connected == ""
        radio.finish.set()
        await _settle()
        assert runner.connected == ADDRESS
        loop.cancel()

    asyncio.run(go())


def test_the_bridge_stops_cleanly_in_the_middle_of_a_search(tmp_path, monkeypatch):
    runner, _ = _runner(tmp_path)

    async def go():
        monkeypatch.setattr(runner_module, "discover", _SlowRadio())
        running = asyncio.create_task(runner.run())
        await _settle()
        await runner.submit_command({"command": "discover"})
        await _settle()
        runner.stop()
        await asyncio.wait_for(running, 5)
        await _settle()
        left = asyncio.all_tasks() - {asyncio.current_task()}
        assert not left

    asyncio.run(go())


# -- a command whose outcome somebody waits for ----------------------------------


def _carry_out(runner: Runner, scenario) -> None:
    """Run ``scenario`` while the runner takes commands."""

    async def go():
        commands = asyncio.create_task(runner._command_loop())
        try:
            async with asyncio.timeout(5):
                await scenario()
        finally:
            commands.cancel()

    asyncio.run(go())


@pytest.mark.parametrize(
    ("payload", "outcome"),
    [
        ({"command": "run", "key": "sniffbt_all"}, ""),
        ({"command": "run", "key": "not_a_key"}, "unknown_key"),
        (
            {"command": "run", "key": "atk_rickroll", "confirm": "atk_rickroll"},
            "terms_not_accepted",
        ),
        ({"command": "connect", "address": ADDRESS}, DEVICE_NOT_FOUND),
    ],
)
def test_the_outcome_of_a_command_is_the_code_it_failed_with_or_nothing(
    tmp_path, monkeypatch, payload, outcome
):
    monkeypatch.setattr(runner_module, "BiscuitBleClient", _FailingClient)
    runner, publisher = _runner(tmp_path)
    runner._ble = _ConnectedClient()  # type: ignore[assignment]

    async def scenario():
        assert await runner.carry_out(payload) == outcome

    _carry_out(runner, scenario)
    # Whoever listens on MQTT is told the same.
    [result] = publisher.results
    assert (result["ok"], result.get("error", "")) == (outcome == "", outcome)


def test_a_command_without_a_biscuit_or_with_a_fault_says_so(tmp_path):
    class Broken(_ConnectedClient):
        async def send(self, command: str) -> None:
            raise RuntimeError(f"internal detail about {ADDRESS}")

    runner, _ = _runner(tmp_path)
    scan = {"command": "run", "key": "sniffbt_all"}

    async def scenario():
        assert await runner.carry_out(scan) == "not_connected"
        runner._ble = Broken()  # type: ignore[assignment]
        assert await runner.carry_out(scan) == INTERNAL_ERROR

    _carry_out(runner, scenario)


class _SlowClient(_ConnectedClient):
    def __init__(self) -> None:
        super().__init__()
        self.go_on = asyncio.Event()

    async def send(self, command: str) -> None:
        await self.go_on.wait()
        await super().send(command)


def test_giving_up_on_a_command_does_no_harm_to_the_next(tmp_path):
    runner, _ = _runner(tmp_path)

    async def scenario():
        client = _SlowClient()
        runner._ble = client  # type: ignore[assignment]
        waiting = asyncio.create_task(runner.carry_out({"command": "run", "key": "sniffbt_all"}))
        await _settle()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        client.go_on.set()
        assert await runner.carry_out({"command": "run", "key": "stopscan"}) == ""
        # The first had been handed over already, and stays in its place.
        assert client.sent == ["CMD:sniffbt:type=all", "CMD:stopscan:"]

    _carry_out(runner, scenario)


def test_a_command_given_up_on_before_its_turn_is_not_sent_later(tmp_path):
    """Whoever sent it has moved on: a scan would start out of nowhere."""
    runner, publisher = _runner(tmp_path)

    async def scenario():
        client = _SlowClient()
        runner._ble = client  # type: ignore[assignment]
        first = asyncio.create_task(runner.carry_out({"command": "run", "key": "sniffbt_all"}))
        await _settle()
        given_up = asyncio.create_task(runner.carry_out({"command": "run", "key": "scan_ap"}))
        await _settle()
        given_up.cancel()
        client.go_on.set()
        assert await first == ""
        assert await runner.carry_out({"command": "run", "key": "stopscan"}) == ""
        assert client.sent == ["CMD:sniffbt:type=all", "CMD:stopscan:"]

    _carry_out(runner, scenario)
    assert len(publisher.results) == 2


def test_what_stands_against_a_command_is_asked_when_its_turn_comes(tmp_path):
    runner, publisher = _runner(tmp_path)
    scan = {"command": "run", "key": "scan_ap"}

    async def scenario():
        client = _ConnectedClient()
        runner._ble = client  # type: ignore[assignment]
        runner.connected = ADDRESS
        # There is nothing yet when it is asked for: the Stop before it is only waiting.
        await runner.submit_command({"command": "stop_scan"})
        refused = await runner.carry_out(
            scan, objection=lambda: "stopped" if runner.scan.told == "idle" else ""
        )
        assert (refused, client.sent) == ("stopped", ["CMD:stopscan:"])
        assert publisher.results[-1]["error"] == "stopped"
        assert await runner.carry_out(scan, objection=lambda: "") == ""
        assert await runner.carry_out(scan) == ""
        assert len(client.sent) == 3

    _carry_out(runner, scenario)


def test_nobody_is_left_waiting_when_the_bridge_ends(tmp_path):
    """The page's request would hold up the end of the app until it gives up by itself."""
    runner, _ = _runner(tmp_path)
    runner.cfg.transport = "uart"  # no search for Biscuits runs beside it
    scan = {"command": "run", "key": "sniffbt_all"}

    async def go():
        client = _SlowClient()
        runner._ble = client  # type: ignore[assignment]
        running = asyncio.create_task(runner.run())
        await asyncio.sleep(0)
        written = asyncio.create_task(runner.carry_out(scan))
        await _settle()
        queued = asyncio.create_task(runner.carry_out(scan))
        await _settle()
        assert not written.done()
        async with asyncio.timeout(5):
            runner.stop()
            assert await running == 0
            assert (await written, await queued) == (LINK_LOST, LINK_LOST)
            # Nobody is there any more to carry out what comes after that.
            assert await runner.carry_out(scan) == LINK_LOST
        assert client.sent == []

    asyncio.run(go())
