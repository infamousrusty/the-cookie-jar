"""Links to this repository's own ``main`` lead to a file that is here.

The documentation site has pages of ``docs/`` only, so a page links to the rest
of the repository by its address on GitHub, on ``main``. A file that a release
brings is not on ``main`` before that release is promoted, so asking GitHub
tells nothing until then: the link check looks such an address up in the commit
it runs on. It does not run for a pull request; these tests do, and look at the
heading that a link names as well.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
MAIN = "https://github.com/infamousrusty/the-cookie-jar/blob/main/"
LINK = re.compile(
    r"https://github\.com/infamousrusty/the-cookie-jar/(?:blob|tree)/main/"
    r"([\w./-]*[\w/-])(?:#([\w-]+))?"
)


def _links() -> dict[tuple[str, str], list[str]]:
    """Each file and heading that is linked to, and where the links stand."""
    found: dict[tuple[str, str], list[str]] = {}
    for suffix in ("md", "py", "yaml", "yml"):
        for path in ROOT.rglob(f"*.{suffix}"):
            if path == Path(__file__) or path.is_symlink() or "node_modules" in path.parts:
                continue
            for target, heading in LINK.findall(path.read_text(encoding="utf-8")):
                found.setdefault((target, heading), []).append(str(path.relative_to(ROOT)))
    return found


def _headings(path: Path) -> set[str]:
    """The names GitHub gives the headings of a page."""
    names: set[str] = set()
    text = re.sub(r"^```.*?^```", "", path.read_text(encoding="utf-8"), flags=re.M | re.S)
    for title in re.findall(r"^#{1,6} +(.+?) *$", text, flags=re.M):
        title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", title)
        name = re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")
        count = sum(1 for other in names if re.fullmatch(rf"{re.escape(name)}(-\d+)?", other))
        names.add(f"{name}-{count}" if count else name)
    return names


def test_every_link_to_main_leads_to_a_file_and_a_heading_that_are_here():
    links = _links()
    assert ("addon/README.md", "the-home-assistant-integration") in links, "the search works"
    for (target, heading), places in links.items():
        assert (ROOT / target).exists(), f"{target} is linked to from {places}"
        if heading:
            assert heading in _headings(ROOT / target), f"{target}#{heading} in {places}"


def _remap() -> tuple[str, str]:
    """What the link check rewrites, and into what, as the workflow says it."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"))
    (step,) = [s for s in workflow["jobs"]["links"]["steps"] if s.get("name") == "Lychee"]
    for name, value in (("workspace", "/checkout"), ("repository", "infamousrusty/the-cookie-jar")):
        step["with"]["args"] = step["with"]["args"].replace(f"${{{{ github.{name} }}}}", value)
    args = re.sub(r"\$\{\{.*?\}\}", "", step["with"]["args"])
    words = shlex.split(args)
    pattern, into = words[words.index("--remap") + 1].split(" ")
    return pattern, into.replace("$1", r"\1")


@pytest.mark.parametrize(
    ("link", "looked_up"),
    [
        (MAIN + "receiver/README.md#exports", "file:///checkout/receiver/README.md#exports"),
        (MAIN.replace("blob", "tree") + "addon", "file:///checkout/addon"),
        # Another branch, a tag, another page or another repository: GitHub is asked.
        (MAIN.replace("main", "dev") + "README.md", None),
        (MAIN.replace("main", "v1.0.0") + "README.md", None),
        (MAIN.replace("blob/main/", "releases"), None),
        (MAIN.replace("the-cookie-jar", "another") + "README.md", None),
        ("https://example.org/?to=" + MAIN + "README.md", None),
    ],
)
def test_the_link_check_looks_up_only_links_to_main_in_the_checkout(link, looked_up):
    pattern, into = _remap()
    assert re.sub(pattern, into, link) == (looked_up or link)
