#!/usr/bin/env python3
"""The dashboard in a real browser: accessibility, layout, keyboard and hostile text.

Run by hand, like the looks of the app's own interface (docs/testing.md); CI has no
browser. It needs Playwright with Chromium, and the file axe.min.js of axe-core, neither
of which is a dependency of this repository:

    pip install playwright && playwright install chromium
    npm pack axe-core && tar xzf axe-core-*.tgz
    python dashboard/tests/browser/check.py http://127.0.0.1:8765/ package/axe.min.js

A saved copy works as well: give its file:// address. Exits with 1 when anything fails.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

ROUTES = [
    "overview", "work", "me", "claude", "pulls", "issues", "branches", "ci", "dependencies",
    "security", "roadmap", "sources", "search?q=aiohttp", "nowhere", "pulls?group=approved",
]  # fmt: skip
WIDTHS = (320, 390, 768, 1280, 1920)
TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]
OVERFLOW = """() => {
  const wide = document.documentElement.clientWidth;
  if (document.documentElement.scrollWidth <= wide) return "";
  const out = [...document.querySelectorAll("body *")].filter(
    (e) => e.getBoundingClientRect().right > wide + 1
      && getComputedStyle(e).position !== "absolute");
  return out.slice(0, 3).map((e) => e.tagName + "." + e.className).join(", ") || "unknown";
}"""


class Report:
    def __init__(self) -> None:
        self.failed: list[str] = []
        self.done = 0

    def check(self, good: bool, what: str) -> None:
        self.done += 1
        if not good:
            self.failed.append(what)
            print("FAIL ", what)


def _open(page: Page, base: str, route: str) -> None:
    page.goto(base.split("#")[0] + "#/" + route)
    # A change of the address alone loads nothing: let the page draw the new section.
    page.evaluate("new Promise((r) => requestAnimationFrame(() => setTimeout(r, 0)))")
    page.wait_for_selector("main h1")


def axe(page: Page, script: str, report: Report, where: str) -> None:
    page.evaluate(script)
    result = page.evaluate(
        "(tags) => axe.run(document, {runOnly: {type: 'tag', values: tags}})", TAGS
    )
    for rule in result["violations"]:
        nodes = "; ".join(n["target"][0] for n in rule["nodes"][:3])
        report.check(False, f"axe {where}: {rule['id']} ({rule['impact']}) {nodes}")
    report.check(True, where)


def everything_open(page: Page) -> None:
    page.evaluate("document.querySelectorAll('details').forEach((d) => { d.open = true; })")
    for button in page.query_selector_all(".open-row")[:3]:
        if button.get_attribute("aria-expanded") == "false":
            button.click()


def layout_and_axe(page: Page, base: str, script: str, report: Report, scheme: str) -> None:
    for route in ROUTES:
        _open(page, base, route)
        for width in WIDTHS:
            page.set_viewport_size({"width": width, "height": 900})
            wide = page.evaluate(OVERFLOW)
            report.check(not wide, f"{scheme} {route} at {width}px is too wide: {wide}")
        for width in (320, 1280):
            page.set_viewport_size({"width": width, "height": 900})
            everything_open(page)
            wide = page.evaluate(OVERFLOW)
            report.check(not wide, f"{scheme} {route} at {width}px, opened, is too wide: {wide}")
            axe(page, script, report, f"{scheme} {route} {width}px")
    # Text at twice the size, without zoom (WCAG 1.4.4).
    page.set_viewport_size({"width": 1280, "height": 900})
    for route in ROUTES:
        _open(page, base, route)
        page.evaluate("document.documentElement.style.fontSize = '200%'")
        wide = page.evaluate(OVERFLOW)
        report.check(not wide, f"{scheme} {route} with text at 200% is too wide: {wide}")
        page.evaluate("document.documentElement.style.fontSize = ''")


def small_targets(page: Page, base: str, report: Report) -> None:
    """WCAG 2.5.8: 24 by 24 pixels, but for links in a sentence."""
    page.set_viewport_size({"width": 390, "height": 900})
    for route in ROUTES:
        _open(page, base, route)
        small = page.evaluate(
            """() => [...document.querySelectorAll("button, select, input, summary, nav a")]
              .filter((e) => e.offsetParent && (e.offsetHeight < 24 || e.offsetWidth < 24))
              .map((e) => e.tagName + ":" + e.textContent.slice(0, 20))"""
        )
        report.check(not small, f"{route}: targets under 24px: {small[:4]}")


def keyboard(page: Page, base: str, report: Report) -> None:
    page.set_viewport_size({"width": 1280, "height": 900})
    _open(page, base, "overview")
    page.reload()
    page.wait_for_selector("main h1")
    page.keyboard.press("Tab")
    report.check(page.evaluate("document.activeElement.id") == "skip", "first Tab: skip link")
    page.keyboard.press("Enter")
    report.check(page.evaluate("document.activeElement.id") == "main", "skip link leads to main")

    page.focus("#find-text")
    page.keyboard.type("aiohttp")
    page.keyboard.press("Enter")
    page.wait_for_selector("main h1:text-is('Search')")
    found = page.inner_text("main")
    report.check("records for" in found, "search by keyboard shows results")
    report.check(page.evaluate("document.activeElement.id") == "main", "focus follows the page")

    _open(page, base, "dependencies")
    page.focus("main input[type=search]")
    page.keyboard.type("aiohttp")
    report.check("q=aiohttp" in page.url, "a filter is in the address")
    report.check("of " in page.inner_text("#announce"), "the number of results is announced")
    page.focus(".open-row")
    outline = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
    report.check(outline != "none", "focus can be seen")
    page.keyboard.press("Enter")
    report.check(page.get_attribute(".open-row", "aria-expanded") == "true", "Enter opens a record")
    here = page.url
    page.focus("nav a[href='#/pulls']")
    page.keyboard.press("Enter")
    page.wait_for_selector("main h1:text-is('Pull requests')")
    page.go_back()
    page.wait_for_selector("tr.detail-row:not([hidden])")
    report.check(page.url == here, "Back returns to the filters and the open record")
    kept = page.input_value("main input[type=search]")
    report.check(kept == "aiohttp", "Back brings the search text back")

    head = page.locator(".records th button").first
    head.focus()
    page.keyboard.press("Enter")
    sort = page.get_attribute(".records th", "aria-sort")
    report.check(sort == "ascending", "sorting by keyboard is told by aria-sort")

    page.set_viewport_size({"width": 390, "height": 800})
    page.focus("#nav-toggle")
    page.keyboard.press("Enter")
    report.check(page.is_visible("#nav"), "the menu opens on a phone")
    page.keyboard.press("Escape")
    report.check(not page.is_visible("#nav"), "Escape closes it")
    report.check(
        page.evaluate("document.activeElement.id") == "nav-toggle", "focus returns to its button"
    )


def hostile(page: Page, base: str, report: Report) -> None:
    """Every text of the snapshot replaced by markup that would run if it were read as such.
    Shown as a saved copy without its policy, so that nothing but the page's own care helps."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from project_dashboard import export

    data = page.request.get(base + "api/snapshot").json()
    bad = "</script><img src=x onerror=window.hit=1><svg onload=window.hit=1>javascript:hit"
    keep = {"source", "state", "owner", "status", "readiness", "priority", "commitment"}
    keep |= {"generated_at", "id", "schema", "freshness", "scan", "update", "severity", "result"}
    keep |= {"ecosystem", "trunk", "release_branch", "promotion", "ci", "verification", "at"}

    def spoil(value: object, key: str = "") -> object:
        if isinstance(value, dict):
            return {k: spoil(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [spoil(v, key) for v in value]
        return bad if isinstance(value, str) and key not in keep else value

    copy = Path("/tmp") / "dashboard-hostile.html"
    copy.write_text(export.page(json.dumps(spoil(data)).encode(), policy=False), "utf-8")
    page.set_viewport_size({"width": 1280, "height": 900})
    for route in ROUTES:
        _open(page, copy.as_uri(), route)
        everything_open(page)
        ran = page.evaluate("window.hit === 1 || document.querySelectorAll('main img').length > 0")
        report.check(not ran, f"{route}: text from the data was read as markup")
        links = page.evaluate(
            "[...document.links].filter((a) => !/^(https|file):/.test(a.protocol + '')).length"
        )
        report.check(not links, f"{route}: a link with another scheme")
    copy.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address")
    parser.add_argument("axe", type=Path)
    arguments = parser.parse_args()
    script = arguments.axe.read_text(encoding="utf-8")
    report = Report()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for scheme in ("dark", "light"):
            context = browser.new_context(color_scheme=scheme, reduced_motion="reduce")
            page = context.new_page()
            problems: list[str] = []
            page.on("pageerror", lambda e, p=problems: p.append(str(e)))
            page.on(
                "console", lambda m, p=problems: p.append(m.text) if m.type == "error" else None
            )
            layout_and_axe(page, arguments.address, script, report, scheme)
            if scheme == "dark":
                small_targets(page, arguments.address, report)
                keyboard(page, arguments.address, report)
                if arguments.address.startswith("http"):
                    hostile(page, arguments.address, report)
            report.check(not problems, f"{scheme}: errors in the console: {problems[:3]}")
            context.close()
        browser.close()
    print(f"{report.done} checks, {len(report.failed)} failed")
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
