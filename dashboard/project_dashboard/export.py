"""The dashboard as one file that needs no server: page, style, code and snapshot.

The interface is written as small modules. They are joined here in the order of their
imports, which works because no two of them use the same top-level name
(tests/test_export.py checks that).
"""

from __future__ import annotations

import base64
import hashlib
import re

from .settings import PACKAGE_DIR

STATIC = PACKAGE_DIR / "static"
IMPORT = re.compile(r'^import\s+(?:\{[^}]*\}\s+from\s+)?"\./([\w-]+\.js)";\n', re.M)


def script() -> str:
    """Every module once, each after the ones it imports."""
    done: list[str] = []
    parts: list[str] = []

    def add(name: str) -> None:
        if name in done:
            return
        done.append(name)
        text = (STATIC / name).read_text(encoding="utf-8")
        for wanted in IMPORT.findall(text):
            add(wanted)
        parts.append(re.sub(r"^export\s+", "", IMPORT.sub("", text), flags=re.M))

    add("app.js")
    return "\n".join(parts)


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def page(snapshot: bytes, policy: bool = True) -> str:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    style = (STATIC / "app.css").read_text(encoding="utf-8")
    code = script()
    # Inside a script element only "</" and "<!--" mean anything; < covers both.
    data = snapshot.decode().replace("<", "\\u003c")
    rules = (
        f"default-src 'none'; script-src {_hash(code)}; style-src {_hash(style)}; "
        "img-src data:; base-uri 'none'; form-action 'none'"
    )
    meta = f'<meta http-equiv="Content-Security-Policy" content="{rules}">\n  ' if policy else ""
    html = html.replace("<title>", meta + "<title>", 1)
    html = html.replace(
        '<link rel="stylesheet" href="assets/app.css">', f"<style>{style}</style>", 1
    )
    return html.replace(
        '<script type="module" src="assets/app.js"></script>',
        f'<script type="application/json" id="snapshot">{data}</script>\n'
        f'  <script type="module">{code}</script>',
        1,
    )
