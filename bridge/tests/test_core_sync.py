"""Guard: the integration's vendored core must stay byte-identical to the bridge.

The shared core (parser, catalogue, commands and the rest below) has a single source of
truth in bridge/biscuit_bridge/. The HA custom integration vendors copies under
custom_components/the_cookie_jar/core/ (it must be self-contained). This test
fails if they drift, so changes can't silently diverge. Re-sync with
scripts/sync_core.sh.
"""

import pathlib

REPO = pathlib.Path(__file__).resolve().parents[2]
SRC = REPO / "bridge" / "biscuit_bridge"
VENDORED = REPO / "custom_components" / "the_cookie_jar" / "core"

CORE_MODULES = [
    "audit.py",
    "parser.py",
    "catalogue.py",
    "commands.py",
    "handshake.py",
    "heard.py",
    "identity.py",
    "legal.py",
    "onboarding.py",
    "scans.py",
    "scan_state.py",
    "stream.py",
]


def test_vendored_core_matches_bridge():
    # Every one of them, so that a module that is vendored later is compared as well.
    vendored = {path.name for path in VENDORED.glob("*.py")} - {"__init__.py"}
    assert vendored == set(CORE_MODULES), "run scripts/sync_core.sh, or list the new module here"
    for m in CORE_MODULES:
        src = (SRC / m).read_bytes()
        dst = (VENDORED / m).read_bytes()
        assert src == dst, f"{m} drifted; run scripts/sync_core.sh"


def test_vendored_terms_match_source():
    """The integration's vendored terms text must match legal/terms/ exactly."""
    src_terms = REPO / "legal" / "terms"
    vendored_terms = REPO / "custom_components" / "the_cookie_jar" / "legal" / "terms"
    src_files = sorted(p.relative_to(src_terms) for p in src_terms.rglob("*.md"))
    assert src_files, "no source terms files found"
    for rel in src_files:
        dst = vendored_terms / rel
        assert dst.exists(), f"vendored terms missing: {rel} (run scripts/sync_core.sh)"
        assert (src_terms / rel).read_bytes() == dst.read_bytes(), (
            f"terms {rel} drifted; run scripts/sync_core.sh"
        )
