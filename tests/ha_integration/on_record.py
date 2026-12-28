"""Reading the audit log, which another thread writes."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar.const import AUDIT_LOG_FILENAME


async def async_written(hass) -> None:
    """Wait until what was put on record is written, by another thread and in its own time."""
    log = integration._audit_log(hass)
    async with asyncio.timeout(5):
        while log._waiting or log._writing.locked():
            await asyncio.sleep(0.001)


def on_record(hass) -> list[dict]:
    """What the file holds once all that was put is in it."""
    log = integration._audit_log(hass)
    log.drain()
    with log._writing:
        file = Path(hass.config.path(AUDIT_LOG_FILENAME))
        lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
    return [json.loads(line) for line in lines]
