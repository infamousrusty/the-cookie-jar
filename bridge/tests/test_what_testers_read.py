"""What somebody who tries the product is told, and what the code then does, agree."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pytest
import yaml

from biscuit_bridge import heard, mqtt_publisher
from biscuit_bridge.access import SUPERVISOR_WITH_GROUPS

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
LIMITS = (DOCS / "known-limitations.md").read_text(encoding="utf-8")
BETA = (DOCS / "beta.md").read_text(encoding="utf-8")
QUICKSTART = (DOCS / "quickstart.md").read_text(encoding="utf-8")
GOVERNANCE = (DOCS / "security/governance.md").read_text(encoding="utf-8")
MANIFEST = yaml.safe_load((ROOT / "addon/config.yaml").read_text(encoding="utf-8"))
CHOOSER = yaml.safe_load((ROOT / ".github/ISSUE_TEMPLATE/config.yml").read_text(encoding="utf-8"))
FORMS = sorted((ROOT / ".github/ISSUE_TEMPLATE").glob("*.yml"))
FORMS.remove(ROOT / ".github/ISSUE_TEMPLATE/config.yml")
NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _entries(name: str) -> int:
    path = ROOT / "receiver/wardrive_receiver/data" / name
    with path.open(encoding="utf-8", newline="") as file:
        return len(list(csv.DictReader(file)))


def test_the_sizes_on_the_page_of_limitations_are_those_in_the_code():
    assert f"room for {heard.MAX_ENTRIES} devices" in LIMITS
    assert heard.KEEP_SECONDS == 1800, "the page says half an hour"
    assert f"at most {mqtt_publisher.MAX_QUEUED_MESSAGES:,} messages wait" in _flat(LIMITS)


def test_the_page_says_how_few_makers_are_known_by_name():
    """Three more pages would have to change with it, so the numbers are counted here."""
    prefixes, companies, services = (
        NUMBERS[_entries(name)]
        for name in (
            "ieee_oui.csv",
            "bluetooth_company_ids.csv",
            "bluetooth_service_uuids.csv",
        )
    )
    assert (
        f"{prefixes} address prefixes, {companies} Bluetooth companies and "
        f"{services} Bluetooth services" in _flat(LIMITS)
    )
    interface = _flat((DOCS / "unified-ui.md").read_text(encoding="utf-8"))
    assert f"({prefixes} prefixes, {companies} companies, {services} services)" in interface


def test_every_page_asks_for_the_same_supervisor():
    for page in (LIMITS, BETA, QUICKSTART):
        assert f"{SUPERVISOR_WITH_GROUPS} or later" in _flat(page)


def test_nobody_goes_from_the_alpha_into_the_beta_without_a_decision():
    assert "1.0.0-beta.1" in MANIFEST["breaking_versions"]
    assert "`1.0.0-beta.1`" in BETA
    assert "Release-As: 1.0.0-beta.1" in GOVERNANCE


def test_the_app_offers_no_way_in_that_cannot_work():
    """The app is given no serial port, so it does not ask which way to reach a Biscuit."""
    assert "transport" not in MANIFEST["options"]
    assert "transport" not in MANIFEST["schema"]
    assert not {"uart", "devices"} & set(MANIFEST)
    names = yaml.safe_load((ROOT / "addon/translations/en.yaml").read_text(encoding="utf-8"))
    assert "transport" not in names["configuration"]


def test_every_part_but_the_biscuit_is_off_until_somebody_switches_it_on():
    options = MANIFEST["options"]
    off = ("receiver_enabled", "radio_enabled", "radio_machines", "attacks_enabled")
    assert {name: options[name] for name in off} == dict.fromkeys(off, False)
    assert options["board_ports"] == []
    page = _flat(BETA)
    assert "Each part but the first is off until you switch it on" in page
    for part in ("A Biscuit", "Boards", "Wardrives", "Software radio", "A gateway"):
        assert f"| **{part}**" in page
    assert "**Not in the beta:** attacks, captures and commands that change something" in page


@pytest.mark.parametrize("page", ["known-limitations.md", "beta.md"])
def test_the_page_is_found_from_where_people_begin(page):
    assert f"docs/{page}" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"({page})" in (DOCS / "index.md").read_text(encoding="utf-8")
    assert f": {page}" in (ROOT / "mkdocs.yml").read_text(encoding="utf-8")


def test_the_forms_are_reached_and_a_blank_issue_is_not_offered():
    assert CHOOSER["blank_issues_enabled"] is False
    linked = set(re.findall(r"issues/new\?template=([\w.-]+)", BETA))
    assert linked == {path.name for path in FORMS}


def test_a_weakness_is_sent_the_private_way():
    private = "/security/advisories/new"
    assert any(link["url"].endswith(private) for link in CHOOSER["contact_links"])
    assert private in BETA


@pytest.mark.parametrize("path", FORMS, ids=lambda path: path.name)
def test_an_issue_form_is_one_that_github_takes(path):
    form = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert {"name", "description", "body"} <= set(form)
    ids = [field["id"] for field in form["body"] if field["type"] != "markdown"]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[\w-]+", i) for i in ids)
    for field in form["body"]:
        assert field["type"] in {"markdown", "textarea", "input", "dropdown", "checkboxes"}
        assert ("value" if field["type"] == "markdown" else "label") in field["attributes"]
        assert set(field) <= {"type", "id", "attributes", "validations"}
    # A label that the repository does not have would be dropped without a word.
    assert set(form.get("labels", [])) <= {"bug", "documentation", "enhancement", "question"}


@pytest.mark.parametrize("path", FORMS, ids=lambda path: path.name)
def test_an_issue_form_keeps_what_is_not_public_out(path):
    form = yaml.safe_load(path.read_text(encoding="utf-8"))
    (boxes,) = [field for field in form["body"] if field["type"] == "checkboxes"]
    asked = [option["label"] for option in boxes["attributes"]["options"] if option["required"]]
    assert any("addresses" in label for label in asked)
    assert any("weakness" in label for label in asked)
    assert "security/advisories/new" in form["body"][0]["attributes"]["value"]


def test_the_release_settings_fit_the_way_into_the_beta():
    package = json.loads((ROOT / "release-please-config.json").read_text(encoding="utf-8"))[
        "packages"
    ]["."]
    assert package["versioning"] == "prerelease"
    current = json.loads((ROOT / ".release-please-manifest.json").read_text(encoding="utf-8"))["."]
    track = re.search(r"-(\w+)\.", current)
    if track is not None:
        # The step itself is a pull request that is ahead of the version by one release.
        assert package["prerelease-type"] in {track[1], "beta"}
