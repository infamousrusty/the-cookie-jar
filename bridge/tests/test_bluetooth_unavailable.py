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
    Runner,
)

ADDRESS = "AA:BB:CC:DD:EE:01"


class BleakDeviceNotFoundError(ble_transport.BleakError):
    """Named as bleak names it; classified by name, as bleak is optional here."""


# -- classifying what bleak raises ---------------------------------------------


@pytest.mark.parametrize(
    ("exc", "code", "about_host"),
    [
        (ble_transport.BleakError("No Bluetooth adapters found."), NO_ADAPTER, True),
        (
            ble_transport.BleakError("No powered Bluetooth adapters found."),
            BLUETOOTH_UNAVAILABLE,
            True,
        ),
        (
            ble_transport.BleakError("[org.bluez.Error.NotReady] Resource Not Ready"),
            BLUETOOTH_UNAVAILABLE,
            True,
        ),
        (
            ble_transport.BleakError("[org.freedesktop.DBus.Error.ServiceUnknown] org.bluez"),
            BLUETOOTH_UNAVAILABLE,
            True,
        ),
        (FileNotFoundError(2, "No such file or directory"), BLUETOOTH_UNAVAILABLE, True),
        (ConnectionRefusedError(111, "Connection refused"), BLUETOOTH_UNAVAILABLE, True),
        (
            BleakDeviceNotFoundError(f"Device with address {ADDRESS} was not found."),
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
        _Scanner(ble_transport.BleakError("No Bluetooth adapters found.")),
    )
    with pytest.raises(BluetoothError) as raised:
        asyncio.run(ble_transport.discover(0.1))
    assert raised.value.code == NO_ADAPTER
    # The original stays attached for the local log.
    assert isinstance(raised.value.__cause__, ble_transport.BleakError)


class _FailingBleakClient:
    """A bleak client whose connect fails as bleak's does."""

    exc: BaseException = BleakDeviceNotFoundError(f"Device with address {ADDRESS} was not found.")

    def __init__(self, address, timeout):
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
    assert "Biscuit Recon integration" in setup[0]["fix"]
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

    def __init__(self, address, on_line):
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
