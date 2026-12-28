"""What the pages say the commands can do is what the catalogue holds.

One section says it, ``docs/command-catalogue.md`` "What the commands can do",
and every page that touches on the subject links there instead of saying it
again. Its numbers and names are compared with the catalogue here, and claims
that are not true any more are kept from coming back.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from biscuit_bridge import heard
from biscuit_bridge.catalogue import ACTIVE, INDEX, MANAGING

ROOT = Path(__file__).resolve().parents[2]
SECTION = "What the commands can do"
ANCHOR = "command-catalogue.md#what-the-commands-can-do"

ATTACKS = {key for key, spec in INDEX.items() if spec.attack}
TRANSMIT = {key for key, spec in INDEX.items() if spec.kind is ACTIVE}
MANAGE = {key for key, spec in INDEX.items() if spec.kind is MANAGING}
LISTEN = set(INDEX) - ATTACKS - TRANSMIT - MANAGE


def _section(name: str = SECTION) -> str:
    text = (ROOT / "docs/command-catalogue.md").read_text(encoding="utf-8")
    _, _, rest = text.partition(f"\n## {name}\n")
    assert rest, f"docs/command-catalogue.md has no section {name!r}"
    return " ".join(rest.split("\n## ")[0].split())


def _bullets() -> list[str]:
    """What the section says about the commands the interlocks leave out."""
    found = re.findall(
        r"- (?:\*\*|The other ).*?(?= - \*\*| - The other | The attack commands cannot)", _section()
    )
    assert len(found) == 3, "the section has one list of three: transmit, manage, listen"
    return found


def _named(text: str) -> set[str]:
    return set(re.findall(r"`([a-z0-9_]+)`", text))


def test_the_numbers_are_those_of_the_catalogue():
    before, _, after = _section().partition("**The interlocks cover")
    assert re.findall(r"\b\d+\b", before) == [str(len(INDEX)), str(len(ATTACKS))]
    first = after.partition(" - ")[0]
    assert re.findall(r"\b\d+\b", first) == [str(len(ATTACKS)), str(len(INDEX) - len(ATTACKS))]
    counts = [re.search(r"\b\d+\b", bullet) for bullet in _bullets()]
    assert [match and match.group() for match in counts] == [
        str(len(TRANSMIT)),
        str(len(MANAGE)),
        str(len(LISTEN)),
    ]
    interlock = " ".join((ROOT / "docs/legal-interlock.md").read_text(encoding="utf-8").split())
    said = re.search(r"They cover the (\d+) attack commands", interlock)
    assert said, "docs/legal-interlock.md says how many commands the interlocks cover"
    assert int(said.group(1)) == len(ATTACKS)


def test_every_command_the_interlocks_leave_out_is_named():
    transmit, manage, listen = _bullets()
    assert _named(transmit) == TRANSMIT
    assert _named(manage) == MANAGE
    assert _named(listen) == {key for key in LISTEN if INDEX[key].capture}


def test_the_stops_that_are_for_everyone_are_named():
    everyone = _section("Who may use a command").partition(" - **For administrators**")[0]
    assert _named(everyone) == {key for key, spec in INDEX.items() if spec.stops}


@pytest.mark.parametrize(
    "page",
    [
        "README.md",
        "bridge/README.md",
        "docs/architecture.md",
        "docs/security.md",
        "docs/biscuit-ble-protocol.md",
        "docs/quickstart.md",
        "docs/legal-interlock.md",
    ],
)
def test_the_pages_link_to_it(page):
    assert ANCHOR in (ROOT / page).read_text(encoding="utf-8")


# Claims these pages once made. The changelog and the decision records keep what
# was true when they were written.
NOT_TRUE = [
    r"TLS everywhere",
    r"All node↔controller traffic",
    r"addresses (in observations )?are (hashed|pseudonymised) by default",
    r"undocumented/offensive",
    r"offensive (commands|modes)[^.|]{0,80}\b(are rejected|not driven|not controlled)",
    r"offensive modes[^|]{0,120}\bnot (\*\*)?(part of|emitted)",
    r"non-root(, hardened)? runtime",
    r"passive commands only",
    r"this repository is private|this private repo",
    r"documented commands only|only the documented command set|undocumented commands are",
]
PAGES = [
    *ROOT.glob("*.md"),
    *(ROOT / "docs").glob("*.md"),
    *(ROOT / "docs/security").glob("*.md"),
    *(ROOT / "docs/sdr").glob("*.md"),
    ROOT / "addon/README.md",
    ROOT / "addon/config.yaml",
    ROOT / "addon/translations/en.yaml",
    ROOT / "bridge/README.md",
    ROOT / ".github/workflows/security.yml",
]


@pytest.mark.parametrize("claim", NOT_TRUE)
def test_a_claim_that_is_not_true_does_not_come_back(claim):
    found = [
        str(page.relative_to(ROOT))
        for page in PAGES
        if page.name != "CHANGELOG.md"
        and re.search(claim, " ".join(page.read_text(encoding="utf-8").split()), re.IGNORECASE)
    ]
    assert not found, f"{claim!r}: not true of this project, or it needs other words"


@pytest.mark.parametrize(
    "page", ["docs/legal-compliance.md", "docs/security.md", "docs/unified-ui.md"]
)
def test_how_much_the_live_list_holds_is_what_the_pages_say(page):
    text = " ".join((ROOT / page).read_text(encoding="utf-8").split())
    said = re.search(r"\b500 devices.*?(\d+) entries of disconnect frames", text)
    assert said, f"{page} does not say how much the live list holds"
    assert sorted(map(int, re.findall(r"\b\d+\b", said.group()))) == sorted(
        (heard.MAX_ENTRIES, heard.MAX_FOUND, heard.MAX_SEARCHED, heard.MAX_DISCONNECTS)
    )
    assert re.search(r"\bthree\b[^.|]{0,40}\bnames\b", text) and heard.MAX_ASKS == 3
