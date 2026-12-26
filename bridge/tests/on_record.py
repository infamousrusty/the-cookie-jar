"""Reading the audit log of a runner that is still running."""

from __future__ import annotations

import json
from pathlib import Path

from biscuit_bridge.runner import Runner


def on_record(runner: Runner) -> list[dict]:
    """What the file holds once all that was put is in it: another thread writes it."""
    runner._audit.drain()
    with runner._audit._writing:
        file = Path(runner.cfg.attacks.audit_log)
        lines = file.read_text(encoding="utf-8").splitlines() if file.exists() else []
    return [json.loads(line) for line in lines]
