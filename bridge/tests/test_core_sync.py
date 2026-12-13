"""Guard: the integration's vendored core must stay byte-identical to the bridge.

The pure-logic core (parser/catalogue/commands/identity) has a single source of
truth in bridge/biscuit_bridge/. The HA custom integration vendors copies under
custom_components/biscuit_recon/core/ (it must be self-contained). This test
fails if they drift, so changes can't silently diverge. Re-sync with
scripts/sync_core.sh.
"""

import pathlib

REPO = pathlib.Path(__file__).resolve().parents[2]
SRC = REPO / "bridge" / "biscuit_bridge"
VENDORED = REPO / "custom_components" / "biscuit_recon" / "core"

CORE_MODULES = ["parser.py", "catalogue.py", "commands.py", "identity.py"]


def test_vendored_core_matches_bridge():
    missing = [m for m in CORE_MODULES if not (VENDORED / m).exists()]
    assert not missing, f"vendored core missing: {missing} (run scripts/sync_core.sh)"
    for m in CORE_MODULES:
        src = (SRC / m).read_bytes()
        dst = (VENDORED / m).read_bytes()
        assert src == dst, f"{m} drifted; run scripts/sync_core.sh"
