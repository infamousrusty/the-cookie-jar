"""Guard: every shipped component reports the release version.

The repository is one release-please package, so one version must describe all
of it. release-please owns ``.release-please-manifest.json`` and rewrites the
other version strings through ``extra-files`` in ``release-please-config.json``.
If a file falls out of that list (or loses its inline annotation) it silently
stops being bumped, and Home Assistant then shows a version that does not match
the release it was installed from. This test fails on that drift.
"""

import json
import pathlib
import re

import biscuit_bridge

REPO = pathlib.Path(__file__).resolve().parents[2]
ANNOTATION = "x-release-please-version"

MANIFEST = "custom_components/the_cookie_jar/manifest.json"
ADDON_CONFIG = "addon/config.yaml"
BRIDGE_INIT = "bridge/biscuit_bridge/__init__.py"
# A gateway tells the app this version, and it is on the page of the machines.
RADIO_INIT = "sdr/cookie_jar_sdr/__init__.py"
GATEWAY_IMAGE = "gateway/image/mkosi.conf"


def _released_version() -> str:
    manifest = json.loads((REPO / ".release-please-manifest.json").read_text())
    return manifest["."]


def _extra_files() -> dict[str, dict[str, str]]:
    config = json.loads((REPO / "release-please-config.json").read_text())
    return {entry["path"]: entry for entry in config["packages"]["."]["extra-files"]}


def _annotated_line(path: str) -> str:
    lines = [line for line in (REPO / path).read_text().splitlines() if ANNOTATION in line]
    assert len(lines) == 1, f"{path}: expected exactly one '{ANNOTATION}' line"
    return lines[0]


def test_integration_manifest_matches_release():
    manifest = json.loads((REPO / MANIFEST).read_text())
    assert manifest["version"] == _released_version()


def test_addon_config_matches_release():
    match = re.match(r'^version: "([^"]+)"', _annotated_line(ADDON_CONFIG))
    assert match, f"{ADDON_CONFIG}: version line is not in the stamped form"
    assert match.group(1) == _released_version()


def test_bridge_package_matches_release():
    assert biscuit_bridge.__version__ == _released_version()
    # The annotation is what lets release-please find the line; without it the
    # constant above would be correct today and stale after the next release.
    assert _annotated_line(BRIDGE_INIT).startswith("__version__ = ")


def test_the_radio_matches_release():
    assert _annotated_line(RADIO_INIT).startswith(f'__version__ = "{_released_version()}"')


def test_the_gateway_image_matches_release():
    # A comment on the line itself would become part of the version, so it is in a block.
    assert (
        "# x-release-please-start-version\n"
        f"ImageVersion={_released_version()}\n"
        "# x-release-please-end\n"
    ) in (REPO / GATEWAY_IMAGE).read_text()


def test_release_please_stamps_every_versioned_file():
    extra = _extra_files()
    assert set(extra) == {MANIFEST, ADDON_CONFIG, BRIDGE_INIT, RADIO_INIT, GATEWAY_IMAGE}
    assert extra[MANIFEST] == {"type": "json", "path": MANIFEST, "jsonpath": "$.version"}
    # 'generic' (annotation-driven) on purpose: release-please's YAML updater
    # re-serialises the whole document and would strip the add-on manifest's
    # comments, so the add-on config must never be listed as type 'yaml' or as a
    # bare path (which selects the YAML updater by file extension).
    assert extra[ADDON_CONFIG] == {"type": "generic", "path": ADDON_CONFIG}
    assert extra[BRIDGE_INIT] == {"type": "generic", "path": BRIDGE_INIT}
    assert extra[RADIO_INIT] == {"type": "generic", "path": RADIO_INIT}
    assert extra[GATEWAY_IMAGE] == {"type": "generic", "path": GATEWAY_IMAGE}
