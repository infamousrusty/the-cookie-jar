"""Guard: the integration's vendored core must stay byte-identical to the bridge.

The shared core (parser, catalogue, commands and the rest) has a single source of
truth in bridge/biscuit_bridge/. The HA custom integration vendors copies under
custom_components/the_cookie_jar/core/ (it must be self-contained). This test
fails if they drift, so changes can't silently diverge. Re-sync with
scripts/sync_core.sh.
"""

import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[2]
SRC = REPO / "bridge" / "biscuit_bridge"
VENDORED = REPO / "custom_components" / "the_cookie_jar" / "core"


def test_vendored_core_matches_bridge():
    """Every file there, not a list kept by hand: a new one is held to it from the start."""
    modules = sorted(path.name for path in VENDORED.glob("*.py") if path.name != "__init__.py")
    assert {"catalogue.py", "commands.py", "identity.py", "parser.py"} <= set(modules)
    for name in modules:
        assert (SRC / name).read_bytes() == (VENDORED / name).read_bytes(), (
            f"{name} drifted; run scripts/sync_core.sh"
        )


def test_the_script_copies_every_file_of_the_core():
    script = (REPO / "scripts" / "sync_core.sh").read_text(encoding="utf-8")
    [copied] = re.findall(r"^for f in (.*); do$", script, re.MULTILINE)
    present = {path.name for path in VENDORED.glob("*.py")} - {"__init__.py"}
    assert set(copied.split()) == present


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
