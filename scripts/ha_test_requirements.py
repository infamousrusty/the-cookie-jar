#!/usr/bin/env python3
"""Print the Python requirements of the Home Assistant components that the
biscuit_recon integration depends on, at the versions the installed Home
Assistant pins.

Home Assistant installs a component's requirements at run time, so the test
harness (pytest-homeassistant-custom-component) does not bring them: importing
``homeassistant.components.bluetooth`` fails until they are present. Reading
them from the installed core's own manifests means the Bluetooth stack under
test is exactly the one that Home Assistant release ships, and it follows the
harness pin in requirements-ha-test.txt without a second list to maintain.

    pip install -r requirements-ha-test.txt
    python scripts/ha_test_requirements.py > ha-components.txt
    pip install -r ha-components.txt
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MANIFEST = REPO / "custom_components" / "biscuit_recon" / "manifest.json"


def components_dir() -> Path:
    """Where the installed Home Assistant keeps its built-in components."""
    import homeassistant

    return Path(homeassistant.__file__).resolve().parent / "components"


def collect(domains: list[str], components: Path) -> list[str]:
    """Requirements of ``domains`` and of everything they depend on."""
    seen: set[str] = set()
    requirements: set[str] = set()
    pending = list(domains)
    while pending:
        domain = pending.pop()
        if domain in seen:
            continue
        seen.add(domain)
        manifest = json.loads((components / domain / "manifest.json").read_text("utf-8"))
        requirements.update(manifest.get("requirements", []))
        pending.extend(manifest.get("dependencies", []))
    return sorted(requirements)


def main() -> int:
    own = json.loads(MANIFEST.read_text(encoding="utf-8"))
    try:
        components = components_dir()
    except ModuleNotFoundError:
        print("homeassistant is not installed; install requirements-ha-test.txt", file=sys.stderr)
        return 1
    print("\n".join(collect(own.get("dependencies", []), components)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
