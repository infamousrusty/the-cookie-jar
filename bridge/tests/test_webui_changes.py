"""The app's "What's new" view: release notes from the shipped changelog.

Covers ADR-0017's contract for the app's own UI:
  * the repository's real CHANGELOG.md parses, newest first, and its first
    release is the version this code reports (release-please bumps both);
  * the endpoint marks the running release, and says when there are no notes;
  * only plain https links to github.com survive; everything else is text;
  * a missing, unreadable or oversized file is "not available", not an error;
  * the route is a read-only GET under the sub-app's security headers.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from biscuit_bridge import __version__  # noqa: E402
from biscuit_bridge.webui_app import build_shell_app  # noqa: E402
from biscuit_bridge.webui_app.changes import (  # noqa: E402
    DEFAULT_CHANGELOG,
    MAX_CHANGELOG_BYTES,
    Changelog,
    parse,
    safe_link,
)

REPO = Path(__file__).resolve().parents[2]

SAMPLE = """\
# Changelog

## [1.2.0](https://github.com/o/r/compare/v1.1.0...v1.2.0) (2026-12-16)


### ⚠ BREAKING CHANGES

* **recon:** `run_command` takes validated arguments only. A caller that
  passed a raw string must pass the named fields instead.

### Features

* **recon:** scan buttons ([#72](https://github.com/o/r/issues/72)) ([9bd41d3](https://github.com/o/r/commit/9bd41d3))
* plain entry without a scope ([abc1234](https://github.com/o/r/commit/abc1234))


### Bug Fixes

* **app:** a [bad link](javascript:alert(1)) and [http one](http://github.com/x) and [other host](https://evil.example/x)

## 1.1.0 (2026-12-13, never tagged or published)

### Features

* first
"""


class StubRunner:
    def state_snapshot(self):
        return {}


def _run(coro):
    return asyncio.run(coro)


async def _get(changelog: Changelog, path: str = "/app/api/changes"):
    parent = web.Application()
    parent.add_subapp("/app/", build_shell_app(StubRunner(), changelog=changelog))
    client = TestClient(TestServer(parent))
    await client.start_server()
    try:
        resp = await client.get(path)
        return resp.status, dict(resp.headers), await resp.json()
    finally:
        await client.close()


# -- parsing -------------------------------------------------------------------


def test_releases_sections_and_entries_are_read_in_file_order():
    releases = parse(SAMPLE)
    assert [r["version"] for r in releases] == ["1.2.0", "1.1.0"]
    newest = releases[0]
    assert newest["note"] == "2026-12-16"
    assert newest["url"] == "https://github.com/o/r/compare/v1.1.0...v1.2.0"
    assert [s["title"] for s in newest["sections"]] == [
        "⚠ BREAKING CHANGES",
        "Features",
        "Bug Fixes",
    ]
    older = releases[1]
    assert older["note"] == "2026-12-13, never tagged or published"
    assert older["url"] is None


def test_an_entry_keeps_its_scope_its_text_and_its_links():
    features = parse(SAMPLE)[0]["sections"][1]["entries"]
    assert features[0] == {
        "scope": "recon",
        "parts": [
            {"text": "scan buttons ("},
            {"text": "#72", "url": "https://github.com/o/r/issues/72"},
            {"text": ") ("},
            {"text": "9bd41d3", "url": "https://github.com/o/r/commit/9bd41d3"},
            {"text": ")"},
        ],
    }
    assert features[1]["scope"] == ""
    assert features[1]["parts"][0] == {"text": "plain entry without a scope ("}


def test_a_wrapped_entry_is_one_entry():
    breaking = parse(SAMPLE)[0]["sections"][0]["entries"]
    assert len(breaking) == 1
    text = "".join(p["text"] for p in breaking[0]["parts"])
    assert text == (
        "`run_command` takes validated arguments only. A caller that "
        "passed a raw string must pass the named fields instead."
    )


def test_only_https_links_to_github_survive_as_links():
    fixes = parse(SAMPLE)[0]["sections"][2]["entries"][0]
    links = [p for p in fixes["parts"] if "url" in p]
    assert links == []
    text = "".join(p["text"] for p in fixes["parts"])
    assert "bad link" in text and "http one" in text and "other host" in text
    assert "javascript" not in json.dumps(fixes)
    assert "evil.example" not in json.dumps(fixes)


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "http://github.com/o/r",
        "https://github.com.evil.example/o/r",
        "https://user@github.com/o/r",
        "https://github.com:8443/o/r",
        "//github.com/o/r",
        "https://[github.com/o/r",
        "data:text/html,x",
    ],
)
def test_unsafe_links_are_refused(url):
    assert safe_link(url) is None


def test_markup_in_the_file_stays_text():
    releases = parse("## 1.0.0\n\n### Features\n\n* <img src=x onerror=alert(1)> **bold**\n")
    (entry,) = releases[0]["sections"][0]["entries"]
    assert entry["parts"] == [{"text": "<img src=x onerror=alert(1)> bold"}]


def test_entries_before_any_section_and_empty_sections():
    releases = parse("## 2.0.0\n* loose entry\n### Empty\n## 1.0.0\n")
    assert releases[0]["sections"] == [
        {"title": "Changes", "entries": [{"scope": "", "parts": [{"text": "loose entry"}]}]}
    ]
    assert releases[1]["sections"] == []


def test_the_repository_changelog_parses_and_leads_with_this_version():
    releases = parse((REPO / "CHANGELOG.md").read_text(encoding="utf-8"))
    assert releases, "CHANGELOG.md has no release headings this parser recognises"
    assert releases[0]["version"] == __version__
    assert releases[0]["sections"], "the current release lists no changes"
    # Every release heading in the file was understood.
    headings = [
        line
        for line in (REPO / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("## ")
    ]
    assert len(releases) == len(headings)
    for release in releases:
        for section in release["sections"]:
            for entry in section["entries"]:
                assert entry["parts"], (release["version"], section["title"])


# -- the endpoint --------------------------------------------------------------


def test_the_running_release_is_marked(tmp_path):
    notes = tmp_path / "CHANGELOG.md"
    notes.write_text(SAMPLE.replace("1.2.0", __version__), encoding="utf-8")
    status, headers, data = _run(_get(Changelog(notes)))
    assert status == 200
    assert "require-trusted-types-for 'script'" in headers["Content-Security-Policy"]
    assert data["version"] == __version__
    assert data["available"] is True
    assert [r["installed"] for r in data["releases"]] == [True, False]


def test_a_build_that_is_not_a_release_marks_nothing(tmp_path):
    notes = tmp_path / "CHANGELOG.md"
    notes.write_text(SAMPLE, encoding="utf-8")
    _, _, data = _run(_get(Changelog(notes)))
    assert data["available"] is True
    assert not any(r["installed"] for r in data["releases"])


def test_no_changelog_is_reported_as_not_available(tmp_path):
    status, _, data = _run(_get(Changelog(tmp_path / "missing.md")))
    assert status == 200
    assert data == {"version": __version__, "available": False, "releases": []}


def test_an_unreadable_changelog_is_not_available(tmp_path):
    # A directory where the file should be: open() fails with an OSError.
    (tmp_path / "CHANGELOG.md").mkdir()
    _, _, data = _run(_get(Changelog(tmp_path / "CHANGELOG.md")))
    assert data["available"] is False


def test_an_oversized_changelog_is_not_read(tmp_path):
    notes = tmp_path / "CHANGELOG.md"
    notes.write_bytes(b"## 1.0.0\n" + b"x" * MAX_CHANGELOG_BYTES)
    _, _, data = _run(_get(Changelog(notes)))
    assert data["available"] is False


def test_the_file_is_read_once(tmp_path):
    notes = tmp_path / "CHANGELOG.md"
    notes.write_text(SAMPLE, encoding="utf-8")
    changelog = Changelog(notes)
    first = changelog.releases()
    notes.unlink()
    assert changelog.releases() is first


def test_the_route_is_read_only(tmp_path):
    async def post():
        parent = web.Application()
        parent.add_subapp(
            "/app/", build_shell_app(StubRunner(), changelog=Changelog(tmp_path / "x.md"))
        )
        client = TestClient(TestServer(parent))
        await client.start_server()
        try:
            resp = await client.post("/app/api/changes", headers={"X-Cookie-Jar-Request": "1"})
            return resp.status
        finally:
            await client.close()

    assert _run(post()) == 405


def test_the_default_source_is_the_copy_staged_beside_the_package():
    # scripts/stage_addon.sh copies CHANGELOG.md to rootfs/biscuit_bridge/,
    # which the Dockerfile copies to /app/biscuit_bridge/.
    import biscuit_bridge

    assert Path(biscuit_bridge.__file__).resolve().parent / "CHANGELOG.md" == DEFAULT_CHANGELOG
