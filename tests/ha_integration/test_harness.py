"""Which Home Assistant these tests run on, against what the project promises."""

from __future__ import annotations

import json
import re
from pathlib import Path

from harness import OLDEST
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION

REPO = Path(__file__).resolve().parents[2]


def test_the_promise_is_kept_by_a_release_that_is_tested():
    hacs = json.loads((REPO / "hacs.json").read_text(encoding="utf-8"))["homeassistant"]
    (app,) = re.findall(
        r'^homeassistant: "([^"]+)"$', (REPO / "addon/config.yaml").read_text("utf-8"), re.M
    )
    assert hacs == app
    promised = tuple(int(part) for part in hacs.split("."))
    running = (MAJOR_VERSION, MINOR_VERSION)
    # The lane for the oldest release runs exactly that one, and not a later one.
    assert running == promised[:2] if OLDEST else running > promised[:2]
