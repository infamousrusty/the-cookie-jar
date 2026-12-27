"""Reading the audit log, which another thread writes."""

from __future__ import annotations

import json
from pathlib import Path

import custom_components.the_cookie_jar as integration
from custom_components.the_cookie_jar.const import AUDIT_LOG_FILENAME


def on_record(hass) -> list[dict]:
    """What the file holds once all that was put is in it."""
    log = integration._audit_log(hass)
    log.drain()
    with log._writing:
        file = Path(hass.config.path(AUDIT_LOG_FILENAME))
        lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
    return [json.loads(line) for line in lines]
