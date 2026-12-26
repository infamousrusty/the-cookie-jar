"""Shared fixtures: load the integration from this repository into a real
Home Assistant test core, and stand in for the Bluetooth link."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Home Assistant imports custom integrations as ``custom_components.<domain>``,
# so the repository root (which holds custom_components/) must be importable.
REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

# Import it now. The test core later puts its own configuration directory,
# which also holds a ``custom_components`` package, at the front of sys.path;
# whichever package is imported first is the one Home Assistant's loader uses.
from fakes import FakeClock, FakeLink  # noqa: E402

import custom_components.the_cookie_jar  # noqa: E402, F401
from custom_components.the_cookie_jar import coordinator  # noqa: E402


@pytest.fixture(autouse=True)
def _use_repository_integration(enable_custom_integrations):
    """Let the test core load custom integrations (off by default in the harness)."""


@pytest.fixture(autouse=True)
def _private_config_dir(hass, tmp_path):
    """Keep the audit log and acceptance ledger out of the harness's own files."""
    hass.config.config_dir = str(tmp_path)


@pytest.fixture
def link():
    fake = FakeLink()
    with (
        patch.object(
            coordinator.bluetooth, "async_ble_device_from_address", fake.device_from_address
        ),
        patch.object(
            coordinator.bluetooth, "async_scanner_devices_by_address", fake.scanner_devices
        ),
        patch("bleak_retry_connector.establish_connection", fake.establish),
    ):
        yield fake


@pytest.fixture
def clock():
    fake = FakeClock()
    with patch.object(coordinator, "time", fake):
        yield fake
