"""The interface's source, and the page that is saved from it."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from project_dashboard import export
from project_dashboard.export import STATIC

SCRIPTS = sorted(STATIC.glob("*.js"))
TOKENS = re.compile(r"(--[\w-]+):\s*(#[0-9a-f]{6});")


@pytest.mark.parametrize("path", SCRIPTS, ids=lambda p: p.name)
def test_no_text_is_ever_read_as_markup_or_code(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                 "new Function", "DOMParser", "createContextualFragment", "srcdoc", "localStorage",
                 "sessionStorage", "document.cookie"):  # fmt: skip
        assert sink not in text, f"{path.name}: {sink}"
    # One place sets an address, behind a check of its scheme (safeHref).
    assert text.count('setAttribute("href"') == (path.name == "ui.js")
    assert not re.search(r'setAttribute\(\s*"(on|style|src)', text)


def test_the_page_loads_nothing_from_elsewhere_and_holds_no_inline_code() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "http" not in html and "style=" not in html and not re.search(r"\son\w+=", html)
    assert "@import" not in (STATIC / "app.css").read_text(encoding="utf-8")
    assert "url(" not in (STATIC / "app.css").read_text(encoding="utf-8")


def _light(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(one: str, other: str) -> float:
    high, low = sorted((_light(one), _light(other)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_the_colours_have_the_contrast_in_both_themes() -> None:
    css = (STATIC / "app.css").read_text(encoding="utf-8")
    dark = dict(TOKENS.findall(css[: css.index("prefers-color-scheme: light")]))
    lighter = css[css.index("prefers-color-scheme: light") :]
    light = {**dark, **dict(TOKENS.findall(lighter[: lighter.index("}\n}")]))}
    for name, theme in (("dark", dark), ("light", light)):
        for ground in ("--bg", "--panel", "--panel-2"):
            for ink in ("--text", "--muted", "--accent"):
                assert _contrast(theme[ink], theme[ground]) >= 4.5, f"{name}: {ink} on {ground}"
            for edge in ("--edge", "--focus"):
                assert _contrast(theme[edge], theme[ground]) >= 3, f"{name}: {edge} on {ground}"
        for tone in ("ok", "warn", "bad", "info"):
            assert _contrast(theme[f"--{tone}-text"], theme[f"--{tone}-bg"]) >= 4.5, (name, tone)
        assert _contrast(theme["--accent-text"], theme["--accent-fill"]) >= 4.5, name


def test_the_modules_can_be_joined() -> None:
    """No name twice at the top level, nothing left of the imports, every module in it."""
    code = export.script()
    names = re.findall(r"^(?:async )?(?:function|const|let|class)\s+(\w+)", code, re.M)
    assert len(names) == len(set(names)), sorted({n for n in names if names.count(n) > 1})
    assert not re.search(r"^\s*(import|export)\b", code, re.M)
    for path in SCRIPTS:
        first = re.search(r"^export (?:async )?(?:function|const) (\w+)", path.read_text(), re.M)
        assert first is None or first.group(1) in names, path.name


def test_the_joined_code_parses(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        # GitHub's runners have Node. There its absence would hide the check.
        assert not os.environ.get("CI"), "node is not installed"
        pytest.skip("node is not installed")
    file = tmp_path / "joined.mjs"
    file.write_text(export.script(), encoding="utf-8")
    done = subprocess.run([node, "--check", str(file)], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_a_saved_page_holds_the_data_and_only_its_own_code() -> None:
    hostile = {"title": "</script><script>alert(1)</script><!--", "schema": 1}
    page = export.page(json.dumps(hostile).encode())
    assert "<script>alert" not in page and page.count("</script>") == 2
    inside = re.search(r'id="snapshot">(.*?)</script>', page, re.S)
    assert inside and json.loads(inside.group(1)) == hostile
    policy = re.search(r'Content-Security-Policy" content="([^"]+)"', page)
    code = re.search(r'<script type="module">(.*?)</script>', page, re.S)
    assert policy and code
    digest = base64.b64encode(hashlib.sha256(code.group(1).encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in policy.group(1)
    assert "assets/" not in page
    assert "Content-Security-Policy" not in export.page(b"{}", policy=False)
