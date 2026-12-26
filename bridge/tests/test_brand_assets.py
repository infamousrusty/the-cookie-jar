"""The brand images Home Assistant shows for the app and the integration.

The Supervisor falls back to a default icon when addon/icon.png is missing, and
Home Assistant (2026.3 and later) reads an integration's images from its
brand/ folder. Both only accept PNG files with fixed names; the size rules are
from https://developers.home-assistant.io/docs/apps/presentation and
https://github.com/home-assistant/brands#image-specification.

Checked from the committed bytes with the standard library only, so the image
tooling used by scripts/render_brand.py is not a CI dependency.
"""

from __future__ import annotations

import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ADDON = REPO / "addon"
BRAND = REPO / "custom_components" / "the_cookie_jar" / "brand"

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
COLOUR_TYPE_RGBA = 6
# The names Home Assistant serves from a brand/ folder.
BRAND_NAMES = {
    f"{theme}{kind}{density}.png"
    for theme in ("", "dark_")
    for kind in ("icon", "logo")
    for density in ("", "@2x")
}
# Generous ceiling: these are downloaded by every browser that lists the app.
MAX_BYTES = 150_000


def read_png(path: Path) -> tuple[int, int, int]:
    """Return (width, height, colour type), checking every chunk's CRC."""
    data = path.read_bytes()
    assert data.startswith(PNG_SIGNATURE), f"{path.name} is not a PNG file"
    offset = len(PNG_SIGNATURE)
    header: tuple[int, int, int] | None = None
    last = b""
    while offset < len(data):
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        kind = data[offset + 4 : offset + 8]
        body = data[offset + 8 : offset + 8 + length]
        (crc,) = struct.unpack(">I", data[offset + 8 + length : offset + 12 + length])
        assert zlib.crc32(kind + body) == crc, f"{path.name}: corrupt {kind!r} chunk"
        if kind == b"IHDR":
            width, height, _depth, colour_type = struct.unpack(">IIBB", body[:10])
            header = (width, height, colour_type)
        last = kind
        offset += 12 + length
    assert header is not None, f"{path.name} has no IHDR chunk"
    assert last == b"IEND", f"{path.name} is truncated"
    assert len(data) <= MAX_BYTES, f"{path.name} is {len(data)} bytes"
    return header


def test_app_icon_is_the_recommended_square():
    assert read_png(ADDON / "icon.png") == (128, 128, COLOUR_TYPE_RGBA)


def test_app_logo_keeps_the_recommended_aspect_ratio():
    width, height, colour_type = read_png(ADDON / "logo.png")
    # Recommended "around 250x100"; shipped at twice that for dense displays.
    assert (width, height) == (500, 200)
    assert colour_type == COLOUR_TYPE_RGBA


@pytest.mark.parametrize(("name", "side"), [("icon.png", 256), ("icon@2x.png", 512)])
def test_integration_icons_are_the_required_squares(name, side):
    assert read_png(BRAND / name) == (side, side, COLOUR_TYPE_RGBA)


@pytest.mark.parametrize(
    ("name", "shortest_side"),
    [("logo.png", 256), ("logo@2x.png", 512), ("dark_logo.png", 256), ("dark_logo@2x.png", 512)],
)
def test_integration_logos_are_landscape_at_the_preferred_height(name, shortest_side):
    width, height, colour_type = read_png(BRAND / name)
    assert height == shortest_side
    assert width > height
    assert colour_type == COLOUR_TYPE_RGBA


def test_light_and_dark_logos_are_the_same_size():
    for density in ("", "@2x"):
        assert read_png(BRAND / f"logo{density}.png") == read_png(BRAND / f"dark_logo{density}.png")


def test_brand_folder_holds_only_names_home_assistant_serves():
    present = {p.name for p in BRAND.iterdir()}
    assert present <= BRAND_NAMES, f"unexpected files: {sorted(present - BRAND_NAMES)}"
    # icon.png is the one HACS and the Marketplace look for.
    assert "icon.png" in present


def test_svg_masters_match_the_drawing_script():
    done = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "render_brand.py"), "--check"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
