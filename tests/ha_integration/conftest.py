"""Shared fixtures: load the integration from this repository into a real
Home Assistant test core, and stand in for the Bluetooth link."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Home Assistant imports custom integrations as ``custom_components.<domain>``,
# so the repository root (which holds custom_components/) must be importable.
# bridge/ holds the app, for the tests that join it to the integration.
REPO = Path(__file__).resolve().parents[2]
for folder in (REPO / "bridge", REPO):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
# The app's stand-ins for boards. Last: some of its test helpers have the names of ours.
sys.path.append(str(REPO / "bridge" / "tests"))

# Import it now. The test core later puts its own configuration directory,
# which also holds a ``custom_components`` package, at the front of sys.path;
# whichever package is imported first is the one Home Assistant's loader uses.
from fakes import FakeClock, FakeLink  # noqa: E402
from homeassistant.setup import async_setup_component  # noqa: E402

import custom_components.the_cookie_jar  # noqa: E402, F401
from biscuit_bridge.ha_boards import HaBoards  # noqa: E402
from biscuit_bridge.ha_devices import HaDevices  # noqa: E402
from biscuit_bridge.supervisor import Access, Way  # noqa: E402
from custom_components.the_cookie_jar import coordinator  # noqa: E402
from custom_components.the_cookie_jar import link as keeper  # noqa: E402


@pytest.fixture(autouse=True)
def _use_repository_integration(enable_custom_integrations):
    """Let the test core load custom integrations (off by default in the harness)."""


@pytest.fixture(autouse=True)
def _private_config_dir(hass, tmp_path):
    """Keep the audit log and acceptance ledger out of the harness's own files."""
    hass.config.config_dir = str(tmp_path)


@pytest.fixture(autouse=True)
def _nothing_that_home_assistant_will_remove(caplog):
    """Home Assistant logs a warning when an integration uses what a later release removes."""
    yield
    said = [r.getMessage() for when in ("setup", "call") for r in caplog.get_records(when)]
    outdated = ("Detected that custom integration 'the_cookie_jar'", "deprecated")
    assert not [m for m in said if "the_cookie_jar" in m and any(o in m for o in outdated)]


@pytest.fixture
def link():
    """The Bluetooth link. An entry that is set up is connected at once: see test_link.py."""
    fake = FakeLink()
    with (
        patch.object(
            coordinator.bluetooth, "async_ble_device_from_address", fake.device_from_address
        ),
        patch.object(
            coordinator.bluetooth, "async_scanner_devices_by_address", fake.scanner_devices
        ),
        patch.object(coordinator.bluetooth, "async_last_service_info", fake.last_service_info),
        patch.object(keeper, "SETTLE_SECONDS", 0.0),
        patch("bleak_retry_connector.establish_connection", fake.establish),
    ):
        yield fake


@pytest.fixture
def clock():
    fake = FakeClock()
    with patch.object(coordinator, "time", fake), patch.object(keeper, "time", fake):
        yield fake


@pytest.fixture
def expected_lingering_timers(request) -> bool:
    """aiohttp arms its heartbeat once more on the last frame of a closing socket.

    The timer finds the socket closed and does nothing; the harness only sees
    that it is there. Only the app's client leaves one.
    """
    return bool({"app_client", "app_boards"} & set(request.fixturenames))


@pytest.fixture
async def app_client(hass, aiohttp_client, hass_access_token, socket_enabled):
    """The app's Home Assistant client, on this core's WebSocket."""
    assert await async_setup_component(hass, "websocket_api", {})
    server = (await aiohttp_client(hass.http.app)).server
    here = Way(token=hass_access_token, host=server.host, port=server.port)
    client = HaDevices(Access(here), "/api/websocket")
    yield client
    await client.close()


@pytest.fixture
async def app_boards(hass, aiohttp_client, hass_access_token, socket_enabled):
    """The app's way to boards through Home Assistant, on this core's WebSocket."""
    assert await async_setup_component(hass, "websocket_api", {})
    server = (await aiohttp_client(hass.http.app)).server
    here = Way(token=hass_access_token, host=server.host, port=server.port)
    return HaBoards(Access(here), "/api/websocket")
