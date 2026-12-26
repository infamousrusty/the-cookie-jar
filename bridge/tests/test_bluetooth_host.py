"""What bleak really raises on a host without usable Bluetooth.

``test_bluetooth_unavailable.py`` builds bleak's exceptions itself. Here bleak
runs unchanged against a private D-Bus daemon, with no BlueZ on it or with a
stand-in whose adapter is absent, cannot do Bluetooth LE or is switched off. A
bleak that reports one of these in another way fails here, not on a user's host.

Needs ``dbus-daemon``. Without it the tests are skipped, unless
``BRIDGE_REQUIRE_DBUS`` is set (as it is in CI), when its absence is a failure.
"""

from __future__ import annotations

import asyncio
import gc
import os
import shutil
import subprocess
import sys

import pytest

from biscuit_bridge.ble_transport import (
    BLUETOOTH_UNAVAILABLE,
    NO_ADAPTER,
    BiscuitBleClient,
    BluetoothError,
    discover,
)

DBUS_DAEMON = shutil.which("dbus-daemon")
LIMIT_SECONDS = 20
ADDRESS = "02:00:00:00:00:01"
CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>system</type>
  <listen>unix:path={path}</listen>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


@pytest.fixture
def system_bus(tmp_path, monkeypatch):
    """A D-Bus daemon of this test's own, as the system bus."""
    if DBUS_DAEMON is None or sys.platform != "linux":
        if os.environ.get("BRIDGE_REQUIRE_DBUS"):
            pytest.fail("BRIDGE_REQUIRE_DBUS is set but dbus-daemon is not installed")
        pytest.skip("needs dbus-daemon")
    config = tmp_path / "bus.conf"
    config.write_text(CONFIG.format(path=tmp_path / "bus"))
    daemon = subprocess.Popen(
        [DBUS_DAEMON, f"--config-file={config}", "--nofork", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        address = daemon.stdout.readline().strip()
        assert address, "dbus-daemon did not start"
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", address)
        yield daemon
    finally:
        daemon.kill()
        daemon.wait()
        daemon.stdout.close()
        # When the bus goes away, dbus-fast leaves a failed write behind that nobody
        # asks about. asyncio logs it when it is collected: here, not in another test.
        gc.collect()


async def bluez(**adapter):
    """A stand-in for BlueZ on the bus, with one adapter if any property is given."""
    from dbus_fast import BusType
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import PropertyAccess, ServiceInterface, dbus_property

    class Adapter(ServiceInterface):
        @dbus_property(access=PropertyAccess.READ)
        def Address(self) -> "s":  # noqa: F821, UP037 - a D-Bus signature
            return "02:00:00:00:00:FF"

        @dbus_property(access=PropertyAccess.READ)
        def Powered(self) -> "b":  # noqa: F821, UP037
            return adapter["powered"]

        @dbus_property(access=PropertyAccess.READ)
        def Roles(self) -> "as":  # noqa: F722
            return adapter["roles"]

    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    if adapter:
        bus.export("/org/bluez/hci0", Adapter("org.bluez.Adapter1"))
    else:
        bus.export("/org/bluez", ServiceInterface("org.bluez.AgentManager1"))
    await bus.request_name("org.bluez")
    return bus


def failure(attempt, **adapter) -> BluetoothError:
    """How ``attempt`` fails; with no BlueZ at all when ``adapter`` is ``bluez=False``."""

    async def body() -> BluetoothError:
        bus = await bluez(**adapter) if adapter.pop("bluez", True) else None
        try:
            with pytest.raises(BluetoothError) as raised:
                async with asyncio.timeout(LIMIT_SECONDS):
                    await attempt()
            return raised.value
        finally:
            if bus is not None:
                bus.disconnect()

    return asyncio.run(body())


def search():
    return discover(0.1)


def connect():
    return BiscuitBleClient(ADDRESS, lambda _line: None).connect()


@pytest.mark.parametrize("attempt", [search, connect])
@pytest.mark.parametrize(
    ("host", "code"),
    [
        ({"bluez": False}, BLUETOOTH_UNAVAILABLE),
        ({}, NO_ADAPTER),
        ({"powered": True, "roles": ["peripheral"]}, NO_ADAPTER),
        ({"powered": False, "roles": ["central"]}, BLUETOOTH_UNAVAILABLE),
    ],
    ids=["no BlueZ", "no adapter", "no Bluetooth LE", "switched off"],
)
def test_a_host_without_usable_bluetooth(system_bus, attempt, host, code):
    error = failure(attempt, **host)
    assert (error.code, error.about_host) == (code, True), error
    assert "Reason" not in error.detail  # the message, not a dump of the exception


@pytest.mark.parametrize("attempt", [search, connect])
def test_a_host_without_a_system_bus(tmp_path, monkeypatch, attempt):
    monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", f"unix:path={tmp_path / 'absent'}")
    error = failure(attempt, bluez=False)
    assert error.code == BLUETOOTH_UNAVAILABLE


async def _until_asked_for(bus, step: str, *, answered: bool) -> None:
    """Be BlueZ for a search, up to the moment that ``step`` of it arrives."""
    from dbus_fast import Message

    arrived: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def answer(message: Message):
        if message.member == step:
            if not arrived.done():
                arrived.set_result(None)
            if not answered:
                return True  # handled, with no answer
        if message.member in ("SetDiscoveryFilter", "StartDiscovery", "StopDiscovery"):
            return Message.new_method_return(message)
        return None

    bus.add_message_handler(answer)
    await arrived


@pytest.mark.parametrize("_run", range(5))
@pytest.mark.parametrize(
    ("step", "answered"),
    [
        ("SetDiscoveryFilter", False),
        ("StartDiscovery", False),
        ("StartDiscovery", True),
        ("StopDiscovery", False),
    ],
)
def test_a_system_bus_that_goes_away_during_a_search(system_bus, step, answered, _run):
    """As when D-Bus or the whole host service is restarted."""

    async def body() -> BluetoothError:
        bus = await bluez(powered=True, roles=["central"])
        asked = asyncio.create_task(_until_asked_for(bus, step, answered=answered))
        searching = asyncio.create_task(discover(0.1))
        async with asyncio.timeout(LIMIT_SECONDS):
            await asked
            system_bus.kill()
            with pytest.raises(BluetoothError) as raised:
                await searching
        return raised.value

    error = asyncio.run(body())
    assert (error.code, error.about_host) == (BLUETOOTH_UNAVAILABLE, True), error
