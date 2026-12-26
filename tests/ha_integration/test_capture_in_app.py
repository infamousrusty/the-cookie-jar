"""The app's capture, run against this integration in a real Home Assistant.

Either half has its own tests with the other played by a stand-in
(``test_websocket.py`` here, ``bridge/tests/test_capture_routes.py`` there).
This one joins the app's own client, source, redaction and review to the real
integration over a real WebSocket, so that the two cannot drift apart unseen.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from homeassistant.setup import async_setup_component
from test_websocket import add_entry, device_id

from custom_components.biscuit_recon import capture

BRIDGE = Path(__file__).resolve().parents[2] / "bridge"
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from biscuit_bridge.capture import CaptureError, CaptureService  # noqa: E402
from biscuit_bridge.capture import service as app_limits  # noqa: E402
from biscuit_bridge.capture.biscuit import BiscuitCapture  # noqa: E402
from biscuit_bridge.ha_devices import HaDevices, HaDevicesError  # noqa: E402

pytestmark = pytest.mark.usefixtures("mock_bluetooth")

SSID = "Smith family"
BSSID = "0A:1B:2C:3D:4E:5F"


@pytest.fixture
def expected_lingering_timers() -> bool:
    """aiohttp arms its heartbeat once more on the last frame of a closing socket.

    The timer finds the socket closed and does nothing; the harness only sees
    that it is there.
    """
    return True


@pytest.fixture
async def app_client(hass, aiohttp_client, hass_access_token, socket_enabled):
    """The app's Home Assistant client, on this core's WebSocket."""
    assert await async_setup_component(hass, "websocket_api", {})
    server = (await aiohttp_client(hass.http.app)).server
    client = HaDevices(hass_access_token, str(server.make_url("/api/websocket")))
    yield client
    await client.close()


async def until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def test_what_a_biscuit_sends_reaches_the_operator_redacted(hass, link, app_client):
    entry = await add_entry(hass)
    device = device_id(hass, entry)
    capture = CaptureService()
    try:
        await capture.start(BiscuitCapture(app_client, device, poll=0.01), seconds=30)

        # More than one page, so the cursor is followed.
        line = f"DATA:AP:{SSID},{BSSID},6,-50,[WPA2_PSK]"
        link.client.send("".join(f"{line}\n" for _ in range(45)).encode())
        await app_client.command(device, "stopscan")
        await until(lambda: capture.status()["lines"] == 46)

        # One window at a time, whoever asks.
        with pytest.raises(HaDevicesError, match="capture_busy"):
            await app_client.capture_start(device, seconds=30, lines=100)

        await capture.stop()
        await until(lambda: capture.status()["state"] == "ready")
        assert capture.status()["ended"] == "stopped"

        lines = capture.review()
        text = "\n".join(item.line.text for item in lines)
        assert "Smith" not in text
        assert BSSID not in text
        assert text.count("[WPA2_PSK]") == 45
        assert (lines[-1].direction, lines[-1].line.text) == ("tx", "CMD:stopscan:")

        # The app took its copy; Home Assistant keeps none.
        assert entry.runtime_data.capture.status()["lines"] == 0
    finally:
        await capture.aclose()


def test_the_integration_gives_what_the_app_may_ask_for():
    assert app_limits.MAX_SECONDS <= capture.MAX_SECONDS
    assert app_limits.MAX_LINES <= capture.MAX_LINES
    assert app_limits.MAX_BYTES <= capture.MAX_BYTES


async def test_a_scan_ends_with_the_capture_that_started_it(hass, link, app_client):
    entry = await add_entry(hass)
    capture = CaptureService()
    try:
        source = BiscuitCapture(app_client, device_id(hass, entry), scan="scan_all", poll=0.01)
        await capture.start(source, seconds=30)
        await until(lambda: capture.status()["lines"] == 1)
        await capture.stop()
        await until(lambda: capture.status()["state"] == "ready")
        assert [item.line.text for item in capture.review()] == ["CMD:scanall:"]
        assert capture.status()["released"] is True
        assert [bytes(data) for data in link.client.writes][-2:] == [
            b"CMD:scanall:",
            b"CMD:stopscan:",
        ]
    finally:
        await capture.aclose()


async def test_unloading_the_integration_ends_the_apps_capture(hass, link, app_client):
    entry = await add_entry(hass)
    capture = CaptureService()
    try:
        await capture.start(
            BiscuitCapture(app_client, device_id(hass, entry), poll=0.01), seconds=30
        )
        link.client.send(b"RSP:OK\n")
        await until(lambda: capture.status()["lines"] == 1)
        assert await hass.config_entries.async_unload(entry.entry_id)
        await until(lambda: capture.status()["state"] == "ready")
        assert capture.status()["ended"] == "interrupted"
        assert len(capture.review()) == 1
    finally:
        await capture.aclose()


async def test_a_biscuit_that_is_not_there(hass, link, app_client):
    await add_entry(hass)
    capture = CaptureService()
    with pytest.raises(HaDevicesError, match="ha_device_not_found"):
        await capture.start(BiscuitCapture(app_client, "0" * 32), seconds=30)
    with pytest.raises(CaptureError, match="not_ready"):
        capture.review()
