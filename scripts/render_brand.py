#!/usr/bin/env python3
"""Draw the project's brand images and render them to the PNG files that ship.

The artwork is defined once, here, as SVG. Running this script rewrites the SVG
masters in assets/brand/ and the PNG files Home Assistant reads:

    addon/icon.png, addon/logo.png
        The app (add-on) icon and logo shown by the Supervisor in the app
        store and the Apps list. Square 128x128 icon and a 2.5:1 logo, per
        https://developers.home-assistant.io/docs/apps/presentation
    custom_components/biscuit_recon/brand/*.png
        The integration's brand images, read by Home Assistant 2026.3 and
        later straight from the integration (and by the Marketplace from the
        repository). 256x256 icon, logo 256 high, and @2x versions of both,
        with dark_ logos for dark themes, per
        https://github.com/home-assistant/brands#image-specification

Usage:
    python scripts/render_brand.py            # rewrite the SVG and PNG files
    python scripts/render_brand.py --check    # fail if an SVG master is stale

Needs CairoSVG and Pillow (not CI dependencies: the PNG files are committed and
bridge/tests/test_brand_assets.py checks them without rendering), and the Inter
font family for the wordmarks. PNG bytes vary with the cairo and font versions
installed, so --check compares the SVG masters only.

The artwork is original to this project. It must not borrow the logo of the
Biscuit hardware vendor or any Home Assistant branding.
"""

from __future__ import annotations

import io
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MASTERS = REPO / "assets" / "brand"
ADDON = REPO / "addon"
INTEGRATION_BRAND = REPO / "custom_components" / "biscuit_recon" / "brand"

FONT_FAMILY = "Inter"

# Palette. The marks carry their own outlines so they read on light and dark
# backgrounds alike; only the wordmark colour changes between themes.
BISCUIT = "#E3A857"
BISCUIT_EDGE = "#A8692A"
RADAR = "#6B3A12"
CHIP = "#43210A"
LID = "#C2562F"
LID_DARK = "#8E3A1C"
GLASS = "#D5EBF2"
GLASS_EDGE = "#2F5D73"
INK_ON_LIGHT = "#3A2412"
INK_ON_DARK = "#F6E7CF"
# One mid-tone for the app logo: the Supervisor has no dark variant of it.
INK_ANY_THEME = "#C9772B"


def biscuit(cx: float, cy: float, r: float) -> str:
    """A round biscuit whose face is a radar display; the chips are the blips."""
    ring = f'fill="none" stroke="{RADAR}" stroke-opacity="0.5" stroke-width="{r * 0.05:.2f}"'
    # Sweep: a 60 degree sector ending on the leading edge at -30 degrees.
    sweep_r = r * 0.86
    x1, y1 = cx + sweep_r * 0.8660, cy - sweep_r * 0.5
    x0, y0 = cx, cy - sweep_r
    chips = [(-0.42, -0.30, 0.10), (0.30, 0.42, 0.11), (-0.22, 0.50, 0.08), (0.36, -0.52, 0.09)]
    return "".join(
        [
            f'<circle cx="{cx}" cy="{cy}" r="{r:.2f}" fill="{BISCUIT}" '
            f'stroke="{BISCUIT_EDGE}" stroke-width="{r * 0.1:.2f}"/>',
            f'<circle cx="{cx}" cy="{cy}" r="{r * 0.34:.2f}" {ring}/>',
            f'<circle cx="{cx}" cy="{cy}" r="{r * 0.64:.2f}" {ring}/>',
            f'<path d="M{cx} {cy} L{x0:.2f} {y0:.2f} A{sweep_r:.2f} {sweep_r:.2f} 0 0 1 '
            f'{x1:.2f} {y1:.2f} Z" fill="{RADAR}" fill-opacity="0.3"/>',
            f'<path d="M{cx} {cy} L{x1:.2f} {y1:.2f}" stroke="{RADAR}" '
            f'stroke-width="{r * 0.07:.2f}" stroke-linecap="round"/>',
            *(
                f'<circle cx="{cx + dx * r:.2f}" cy="{cy + dy * r:.2f}" r="{rr * r:.2f}" '
                f'fill="{CHIP}"/>'
                for dx, dy, rr in chips
            ),
            f'<circle cx="{cx}" cy="{cy}" r="{r * 0.08:.2f}" fill="{RADAR}"/>',
        ]
    )


def jar() -> str:
    """A lidded glass jar holding the radar biscuit, on a 256x256 canvas."""
    return "".join(
        [
            f'<rect x="102" y="8" width="52" height="30" rx="13" fill="{LID_DARK}"/>',
            f'<rect x="30" y="72" width="196" height="176" rx="50" fill="{GLASS}" '
            f'stroke="{GLASS_EDGE}" stroke-width="12"/>',
            f'<rect x="46" y="30" width="164" height="42" rx="15" fill="{LID}" '
            f'stroke="{LID_DARK}" stroke-width="8"/>',
            biscuit(128, 162, 62),
            '<path d="M56 128 Q56 104 76 98" fill="none" stroke="#FFFFFF" '
            'stroke-opacity="0.85" stroke-width="9" stroke-linecap="round"/>',
        ]
    )


def svg(width: float, height: float, body: str, view: str | None = None) -> str:
    view_box = view or f"0 0 {width:g} {height:g}"
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}" height="{height:g}" '
        f'viewBox="{view_box}">{body}</svg>\n'
    )


def text(x: float, y: float, size: float, weight: int, colour: str, value: str) -> str:
    return (
        f'<text x="{x:g}" y="{y:g}" font-family="{FONT_FAMILY}" font-size="{size:g}" '
        f'font-weight="{weight}" fill="{colour}">{value}</text>'
    )


def addon_icon() -> str:
    return svg(256, 256, jar())


def addon_logo() -> str:
    # 500x200 canvas (the recommended 250x100 at twice the density).
    mark = f'<g transform="translate(14 12) scale(0.6875)">{jar()}</g>'
    words = text(204, 84, 36, 600, INK_ANY_THEME, "The") + text(
        202, 148, 54, 800, INK_ANY_THEME, "Cookie Jar"
    )
    return svg(500, 200, mark + words)


def integration_icon() -> str:
    return svg(256, 256, biscuit(128, 128, 115))


def integration_logo(ink: str) -> str:
    # 256 high; the width is the mark plus the two-line wordmark, with no margin
    # (the brands specification asks for trimmed images).
    words = text(284, 118, 104, 800, ink, "Biscuit") + text(286, 222, 104, 800, ink, "Recon")
    return svg(680, 256, biscuit(128, 128, 115) + words)


@dataclass(frozen=True)
class Output:
    master: str  # file name in assets/brand/
    source: str  # the SVG document
    targets: tuple[tuple[Path, int], ...]  # (PNG path, height in pixels)
    trim: bool = False  # crop transparent margins, keeping the height


def outputs() -> tuple[Output, ...]:
    return (
        Output("the-cookie-jar-icon.svg", addon_icon(), ((ADDON / "icon.png", 128),)),
        Output("the-cookie-jar-logo.svg", addon_logo(), ((ADDON / "logo.png", 200),)),
        Output(
            "biscuit-recon-icon.svg",
            integration_icon(),
            ((INTEGRATION_BRAND / "icon.png", 256), (INTEGRATION_BRAND / "icon@2x.png", 512)),
        ),
        Output(
            "biscuit-recon-logo.svg",
            integration_logo(INK_ON_LIGHT),
            ((INTEGRATION_BRAND / "logo.png", 256), (INTEGRATION_BRAND / "logo@2x.png", 512)),
            trim=True,
        ),
        Output(
            "biscuit-recon-logo-dark.svg",
            integration_logo(INK_ON_DARK),
            (
                (INTEGRATION_BRAND / "dark_logo.png", 256),
                (INTEGRATION_BRAND / "dark_logo@2x.png", 512),
            ),
            trim=True,
        ),
    )


def require_font() -> None:
    """Refuse to render wordmarks in a fallback font."""
    try:
        matched = subprocess.run(
            ["fc-match", "--format=%{family}", FONT_FAMILY],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as err:
        raise SystemExit(f"error: cannot check for the {FONT_FAMILY} font: {err}") from err
    if FONT_FAMILY not in matched.split(","):
        raise SystemExit(
            f"error: the {FONT_FAMILY} font is not installed (fontconfig would use {matched!r})"
        )


def render(output: Output) -> None:
    # Imported here: optional tool dependencies (see the module docstring), so
    # that --check runs without them.
    import cairosvg
    from PIL import Image

    for path, height in output.targets:
        png = cairosvg.svg2png(bytestring=output.source.encode(), output_height=height)
        image = Image.open(io.BytesIO(png)).convert("RGBA")
        if output.trim:
            left, _, right, _ = image.getbbox()
            image = image.crop((left, 0, right, image.height))
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, format="PNG", optimize=True)
        print(f"wrote {path.relative_to(REPO)} {image.width}x{image.height}")


def main(argv: list[str]) -> int:
    check = "--check" in argv[1:]
    stale = False
    if not check:
        require_font()
        MASTERS.mkdir(parents=True, exist_ok=True)
    for output in outputs():
        master = MASTERS / output.master
        if check:
            current = master.read_text(encoding="utf-8") if master.exists() else None
            if current != output.source:
                print(f"[STALE] {master.relative_to(REPO)}")
                stale = True
            continue
        master.write_text(output.source, encoding="utf-8")
        render(output)
    if stale:
        print("Run scripts/render_brand.py and commit the result.")
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
