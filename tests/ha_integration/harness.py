"""Home Assistant's own test helpers, from whichever package has them here.

Home Assistant publishes them as ``pytest-homeassistant`` since 2026.11
(requirements-ha-test.txt). For the oldest release that the project supports
there is only the package that extracted them before (requirements-ha-test-min.txt).
Tests import them from this module and never from either package.
"""

from __future__ import annotations

from importlib.util import find_spec

# Whether this is the environment with the oldest Home Assistant.
OLDEST = find_spec("pytest_homeassistant") is None

if not OLDEST:
    from pytest_homeassistant.common import (
        MockConfigEntry,
        MockModule,
        MockPlatform,
        MockUser,
        async_fire_mqtt_message,
        async_fire_time_changed,
        mock_config_flow,
        mock_integration,
        mock_platform,
    )
    from pytest_homeassistant.components.recorder.common import async_wait_recording_done
else:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        MockModule,
        MockPlatform,
        MockUser,
        async_fire_mqtt_message,
        async_fire_time_changed,
        mock_config_flow,
        mock_integration,
        mock_platform,
    )
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )

__all__ = [
    "OLDEST",
    "MockConfigEntry",
    "MockModule",
    "MockPlatform",
    "MockUser",
    "async_fire_mqtt_message",
    "async_fire_time_changed",
    "async_wait_recording_done",
    "mock_config_flow",
    "mock_integration",
    "mock_platform",
]
