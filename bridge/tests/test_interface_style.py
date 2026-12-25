"""The interface's stylesheet and page: what a reader needs from every screen.

Whether a page looks right takes a browser and an eye. What is checked here is
what one careless line would take away without anyone noticing: text that can
be read (WCAG 2.2 AA contrast, also with the richer colours of a wide-gamut
screen, which few developers have in front of them), sizes that follow the
reader's own text size, and a page that can be zoomed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import biscuit_bridge.webui_app as webui_app

_STATIC = Path(webui_app.__file__).parent / "static"
_CSS = re.sub(r"/\*.*?\*/", "", (_STATIC / "app.css").read_text(encoding="utf-8"), flags=re.DOTALL)
_PAGE = (_STATIC / "index.html").read_text(encoding="utf-8")
_SCRIPTS = "\n".join(path.read_text(encoding="utf-8") for path in _STATIC.glob("*.js"))


def _blocks(css: str) -> list[tuple[str, str]]:
    """Each top-level rule of ``css``: what stands before its braces, and in them."""
    found, depth, start, head = [], 0, 0, ""
    for at, char in enumerate(css):
        if char == "{":
            if depth == 0:
                head, start = css[start:at].strip(), at + 1
            depth += 1
        elif char == "}":
            depth -= 1
            assert depth >= 0, "a brace too many"
            if depth == 0:
                found.append((head, css[start:at]))
                start = at + 1
    assert depth == 0, "a brace is not closed"
    return found


def _rules(css: str) -> list[tuple[str, str, str]]:
    """(the at-rules around it, selector, declarations) of every style rule."""
    rules = []
    for head, body in _blocks(css):
        if head.startswith("@"):
            rules += [(f"{head} {outer}".strip(), sel, decl) for outer, sel, decl in _rules(body)]
        else:
            rules.append(("", head, body))
    return rules


def _declarations(body: str) -> list[tuple[str, str]]:
    pairs = [line.split(":", 1) for line in body.split(";") if line.strip()]
    return [(name.strip(), " ".join(value.split())) for name, value in pairs]


_RULES = _rules(_CSS)


def _tokens(*around: str) -> dict[str, str]:
    """The tokens of ``:root`` inside at-rules that name every one of ``around``.

    A later block wins over an earlier one, as it does in a browser.
    """
    found: dict[str, str] = {}
    for outer, selector, body in _RULES:
        if (
            ":root" in re.split(r"\s*,\s*", selector)
            and all(part in outer for part in around)
            and bool(outer) == bool(around)
        ):
            found |= dict(_declarations(body))
    assert found, f"no tokens for {around}"
    return found


def _luminance(colour: str) -> float:
    """Relative luminance (WCAG 2.2) of ``#rrggbb`` or ``color(display-p3 r g b)``."""
    if colour.startswith("#"):
        parts = [int(colour[at : at + 2], 16) / 255 for at in (1, 3, 5)]
        weights = (0.2126, 0.7152, 0.0722)
    else:
        found = re.fullmatch(r"color\(display-p3 ([\d.]+) ([\d.]+) ([\d.]+)\)", colour)
        assert found, colour
        parts = [float(part) for part in found.groups()]
        # The second row of the matrix from linear Display P3 to XYZ (CSS Color 4).
        weights = (0.22897, 0.69174, 0.07929)
    assert all(0 <= part <= 1 for part in parts), colour
    linear = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return sum(weight * part for weight, part in zip(weights, linear, strict=True))


def _contrast(one: str, other: str) -> float:
    high, low = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


_GROUNDS = ("--bg", "--panel", "--panel-2")
_TEXT = [(ink, ground) for ink in ("--text", "--muted", "--accent") for ground in _GROUNDS] + [
    ("--accent-text", "--accent-fill"),
    ("--accent-text", "--accent-hover"),
    ("--ok-text", "--ok-bg"),
    ("--warn-text", "--warn-bg"),
    ("--warn-text", "--panel"),
    ("--danger", "--panel"),
]
# What is not text: the edge of a field, and the ring round what has focus.
_MARKS = [("--edge", "--panel"), ("--edge", "--panel-2")] + [
    ("--focus", ground) for ground in _GROUNDS
]


@pytest.mark.parametrize("extra", [(), ("color-gamut: p3",), ("prefers-contrast: more",)])
def test_text_and_marks_can_be_told_from_what_is_behind_them(extra):
    tokens = _tokens() | (_tokens(*extra) if extra else {})
    for least, pairs in ((4.5, _TEXT), (3, _MARKS)):
        for ink, ground in pairs:
            contrast = _contrast(tokens[ink], tokens[ground])
            assert contrast >= least, f"{ink} on {ground}: {contrast:.2f}:1"


def test_the_contrast_formula():
    assert _contrast("#ffffff", "#000000") == pytest.approx(21)
    assert _contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)
    # White and black are the same in both; the richest green is not.
    assert _contrast("color(display-p3 1 1 1)", "#000000") == pytest.approx(21, abs=0.01)
    assert _luminance("color(display-p3 0 1 0)") < _luminance("#00ff00")


def test_the_richer_colours_wait_for_a_browser_and_a_screen_that_have_them():
    for outer, _selector, body in _RULES:
        if "display-p3" in body:
            assert "color-gamut: p3" in outer
            assert "@supports (color: color(display-p3" in outer
    assert set(_tokens("color-gamut: p3")) <= set(_tokens())


_COLOUR = re.compile(
    r"#[0-9a-f]{3,8}\b|\b(?:rgb|hsl|hwb|lab|lch|oklab|oklch|color|color-mix|light-dark)a?\(",
    re.IGNORECASE,
)
_PAINTS = re.compile(r"color|(?:.+-)?color|background|border(?:-[a-z-]+)?|outline|fill|stroke")
# Words that stand in those places and are no colour, or one the reader chose.
_NO_COLOUR = {
    *("none", "transparent", "currentcolor", "inherit", "highlight"),
    *("solid", "dashed", "dotted", "collapse", "deg", "linear-gradient"),
    *("px", "rem", "em", "max", "min", "calc", "var"),
}
# Colours that do not come from a token, and where: on the map, whose ground is
# light in any theme, and two that are seen through.
_OWN_COLOURS = {
    (".app-nav", "box-shadow"),
    (".btn.danger:hover", "background"),
    (".map-canvas", "background-color"),
    (".map-canvas", "color"),
    (".map-canvas:focus-visible", "outline"),
    (".map-credit", "background"),
    (".map-credit", "color"),
    (".swatch", "border"),
    (".swatch.cluster", "background-color"),
}


def _own_colour(name: str, value: str) -> bool:
    """Whether a declaration brings a colour that is no token's."""
    if _COLOUR.search(value):
        return True
    words = re.sub(r"--[a-z0-9-]+", "", value)
    return bool(_PAINTS.fullmatch(name)) and any(
        word.lower() not in _NO_COLOUR for word in re.findall(r"[a-zA-Z][a-zA-Z-]*", words)
    )


def test_a_colour_comes_from_a_token():
    """The contrast above is worked out for the tokens: a colour of its own escapes it."""
    own = {
        (selector, name)
        for _outer, selector, body in _RULES
        for name, value in _declarations(body)
        if not name.startswith("--") and _own_colour(name, value)
    }
    assert own == _OWN_COLOURS


def test_what_counts_as_a_colour_of_its_own():
    for value in ("#4a4f58", "#4A4F58", "dimgray", "Black", "color-mix(in srgb, red, var(--bg))"):
        assert _own_colour("color", value), value
        assert _own_colour("border-top", f"1px solid {value}"), value
    assert _own_colour("box-shadow", "0 1px 2px rgb(0 0 0 / 0.5)")
    for value in ("var(--muted)", "transparent", "inherit", "1px solid var(--border)"):
        assert not _own_colour("border", value), value


def test_a_colour_token_has_a_value_only_where_its_contrast_is_worked_out():
    """One given for touch screens alone, or for a part of the page, is not."""
    known = ("", "color-gamut: p3", "prefers-contrast: more")
    for outer, selector, body in _RULES:
        for name, value in _declarations(body):
            if name.startswith("--") and _COLOUR.search(value):
                assert selector == ":root", f"{selector}: {name}"
                assert outer == "" or any(part and part in outer for part in known), (
                    f"{outer}: {name}"
                )


def _follows_the_reader(value: str, tokens: dict[str, str]) -> bool:
    """Whether a font size grows and shrinks with the size the reader has set."""
    while token := re.fullmatch(r"var\((--[a-z-]+)\)", value):
        value = tokens[token[1]]
    if value == "inherit" or re.fullmatch(r"[\d.]+rem", value):
        return True
    # px only as the least a field may have.
    if value == "max(16px, 1rem)":
        return True
    # The part that goes with the window lies between two that go with the reader.
    return bool(re.fullmatch(r"clamp\([\d.]+rem, [^()]+, [\d.]+rem\)", value))


def test_text_follows_the_size_the_reader_chose():
    for outer, selector, body in _RULES:
        tokens = _tokens() | (_tokens("pointer: coarse") if "pointer: coarse" in outer else {})
        for name, value in _declarations(body):
            if name == "font":
                whole_page = selector == "html" and value == "-apple-system-body"
                assert value == "inherit" or whole_page, f"{outer} {selector}: {value}"
            if name != "font-size":
                continue
            if selector == "html":
                assert re.fullmatch(r"clamp\(100%, [^()]+, 1\d\d(?:\.\d+)?%\)", value), value
                continue
            assert _follows_the_reader(value, tokens), f"{outer} {selector}: {value}"
    touch = _tokens() | _tokens("pointer: coarse")
    for name in touch:
        if name.startswith("--size"):
            assert _follows_the_reader(touch[name], touch), f"{name}: {touch[name]}"


def test_a_finger_gets_fields_and_targets_that_are_large_enough():
    touch = _tokens("pointer: coarse")
    assert touch["--field"] == "max(16px, 1rem)"
    assert touch["--tap"] == "max(44px, 2.75rem)"
    # Under 16px an iPhone zooms into the page when the field is chosen: no rule
    # gives a field a size of its own.
    for outer, selector, body in _RULES:
        for one in re.split(r"\s*,\s*", selector):
            if re.search(r"(?:^|[\s>.])(?:input|select|textarea)\b[^\s]*$", one):
                assert (
                    dict(_declarations(body)).get("font-size", "var(--field)") == "var(--field)"
                ), f"{outer} {selector}"


def test_an_empty_cell_stays_in_its_column():
    """Not displayed, it is gone for a screen reader too, which then reads the
    cells after it under the headings before theirs."""
    rules = [body for _o, selector, body in _RULES if ".none" in selector]
    gone = {"display", "visibility", "content-visibility"}
    assert rules and not any(gone & dict(_declarations(body)).keys() for body in rules)


def test_the_page_can_be_zoomed():
    viewport = re.search(r'<meta name="viewport" content="([^"]*)">', _PAGE)
    assert viewport and "width=device-width" in viewport[1]
    assert "user-scalable" not in viewport[1] and "maximum-scale" not in viewport[1]


def test_a_token_is_never_given_twice_in_one_rule():
    """The usual fallback, an old value and then a newer one, fails for a token.

    A browser that does not know the second value keeps it all the same, and
    every property that uses it is then dropped. The newer value belongs on the
    property itself, or behind ``@supports``.
    """
    for outer, selector, body in _RULES:
        names = [name for name, _value in _declarations(body) if name.startswith("--")]
        assert len(names) == len(set(names)), f"{outer} {selector}"
        for name, value in _declarations(body):
            if name.startswith("--"):
                assert not re.search(r"\d(?:cq|dv|sv|lv)[a-z]+\b", value), (
                    f"{selector}: {name}: {value}"
                )


def test_every_token_and_every_class_is_there_and_is_used():
    defined = {
        name for _o, _s, body in _RULES for name, _v in _declarations(body) if name.startswith("--")
    }
    used = set(re.findall(r"var\((--[a-z0-9-]+)", _CSS))
    assert used <= defined, f"not defined: {used - defined}"
    assert defined <= used, f"not used: {defined - used}"
    styled = {
        name for _o, selector, _b in _RULES for name in re.findall(r"\.([a-z][a-z0-9-]*)", selector)
    }
    words = set(re.findall(r"[a-z][a-z0-9-]*", _SCRIPTS + _PAGE))
    assert styled <= words, f"no page has the class: {styled - words}"


def test_the_stylesheet_fetches_nothing():
    assert "@import" not in _CSS and "url(" not in _CSS and "@font-face" not in _CSS


def test_the_page_leaves_the_safe_areas_to_home_assistant():
    """Home Assistant pads its panels clear of a notch, and an iPhone still
    reports the insets inside the frame: padding here would come on top."""
    assert "safe-area-inset" not in _CSS + _SCRIPTS
