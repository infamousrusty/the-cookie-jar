"""Release notes for the app's "What's new" view, read from the shipped changelog.

The repository has one changelog, ``CHANGELOG.md`` at its root, written by
release-please. The same file reaches an operator twice (ADR-0017):

* the Supervisor's app page and update dialog read ``addon/CHANGELOG.md``,
  a symbolic link to it inside the app repository;
* the image carries a copy staged beside this package
  (``scripts/stage_addon.sh``), which this module turns into data for the
  app's own UI.

Nothing here renders Markdown or HTML. The file is reduced to plain data
(releases, sections, entries, each entry a list of text and link parts) and
the page sets every part as text, so the strict CSP and Trusted Types policy of
the UI hold whatever the file contains. A link survives only when it is an
``https://github.com/`` address; anything else is kept as its label alone.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("biscuit_bridge.webui_app.changes")

# Where stage_addon.sh puts the changelog in the image: beside the package, so
# the existing `COPY rootfs/biscuit_bridge/` brings it along. A source checkout
# has no copy there and the view says so.
DEFAULT_CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"

# A release-please changelog for years of alphas is tens of kilobytes. A file
# far larger than that is not the one this app shipped with.
MAX_CHANGELOG_BYTES = 1024 * 1024

# Release heading: "## [1.0.0-alpha.6](https://...) (2026-12-16)" or, for a
# first release or a hand-written one, "## 0.1.1 (2026-12-13, note)".
_RELEASE = re.compile(
    r"^##\s+(?:\[(?P<linked>[^\]]+)\]\((?P<url>[^)\s]+)\)|(?P<plain>\S+))"
    r"(?:\s+\((?P<note>[^)]*)\))?\s*$"
)
_SECTION = re.compile(r"^###\s+(?P<title>.+?)\s*$")
_ENTRY = re.compile(r"^[*-]\s+(?P<body>.*)$")
_SCOPE = re.compile(r"^\*\*(?P<scope>[^*]{1,64}?):\*\*\s*")
_LINK = re.compile(r"\[(?P<label>[^\]]*)\]\((?P<url>[^)\s]*)\)")
_EMPHASIS = re.compile(r"\*\*|__")


def safe_link(url: str) -> str | None:
    """The URL if it is a plain https link to github.com, otherwise None."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != "github.com":
        return None
    # No credentials and no port: the netloc is exactly the host name.
    if parts.netloc != "github.com":
        return None
    return url


def _append_parts(out: list[dict[str, str]], text: str) -> list[dict[str, str]]:
    """Split Markdown into text and (allowed) link parts, appended to ``out``.

    Adjacent text is merged, so a wrapped line continues the text before it.
    """

    def add_text(chunk: str) -> None:
        chunk = _EMPHASIS.sub("", chunk)
        if not chunk:
            return
        if out and "url" not in out[-1]:
            out[-1]["text"] += chunk
        else:
            out.append({"text": chunk})

    position = 0
    for match in _LINK.finditer(text):
        add_text(text[position : match.start()])
        label = _EMPHASIS.sub("", match.group("label"))
        url = safe_link(match.group("url"))
        if url is None:
            add_text(label)
        else:
            out.append({"text": label, "url": url})
        position = match.end()
    add_text(text[position:])
    return out


@dataclass
class _Section:
    title: str
    entries: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class _Release:
    version: str
    note: str
    url: str | None
    sections: list[_Section] = field(default_factory=list)


def parse(markdown: str) -> list[dict[str, Any]]:
    """Releases in file order (newest first, as release-please writes them).

    Lines that are none of a release heading, a section heading, a list entry
    or an indented continuation of an entry are ignored: the view shows what
    the changelog records about each release, not its prose.
    """
    releases: list[_Release] = []
    entry: dict[str, Any] | None = None
    for raw in markdown.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        heading = _RELEASE.match(line)
        if heading:
            version = heading.group("linked") or heading.group("plain")
            url = heading.group("url")
            releases.append(
                _Release(
                    version=version,
                    note=(heading.group("note") or "").strip(),
                    url=safe_link(url) if url else None,
                )
            )
            entry = None
            continue
        if not releases:
            continue  # the "# Changelog" title and anything before a release
        release = releases[-1]
        section = _SECTION.match(line)
        if section:
            release.sections.append(_Section(title=_EMPHASIS.sub("", section.group("title"))))
            entry = None
            continue
        item = _ENTRY.match(line)
        if item:
            if not release.sections:
                release.sections.append(_Section(title="Changes"))
            body = item.group("body")
            scope = _SCOPE.match(body)
            entry = {
                "scope": scope.group("scope") if scope else "",
                "parts": _append_parts([], body[scope.end() :] if scope else body),
            }
            release.sections[-1].entries.append(entry)
            continue
        if entry is not None and raw[:1].isspace():
            # A wrapped entry (release-please indents a breaking change's body).
            _append_parts(entry["parts"], " " + line.strip())
    return [
        {
            "version": r.version,
            "note": r.note,
            "url": r.url,
            "sections": [{"title": s.title, "entries": s.entries} for s in r.sections if s.entries],
        }
        for r in releases
    ]


class Changelog:
    """The shipped changelog, read and parsed once on first use.

    The file is part of the image and does not change while the app runs, so
    one read serves every request. A missing, oversized or unreadable file is
    reported once in the log and the view says the notes are not available.
    """

    def __init__(self, path: Path = DEFAULT_CHANGELOG) -> None:
        self._path = path
        self._releases: list[dict[str, Any]] | None = None
        self._loaded = False

    def releases(self) -> list[dict[str, Any]] | None:
        if not self._loaded:
            self._loaded = True
            self._releases = self._read()
        return self._releases

    def _read(self) -> list[dict[str, Any]] | None:
        try:
            with self._path.open("rb") as handle:
                data = handle.read(MAX_CHANGELOG_BYTES + 1)
        except FileNotFoundError:
            log.info("no changelog at %s: the What's new view has nothing to show", self._path)
            return None
        except OSError as err:
            log.warning("changelog at %s cannot be read: %s", self._path, err.strerror)
            return None
        if len(data) > MAX_CHANGELOG_BYTES:
            log.warning(
                "changelog at %s is larger than %d bytes and is not shown",
                self._path,
                MAX_CHANGELOG_BYTES,
            )
            return None
        return parse(data.decode("utf-8", errors="replace"))
