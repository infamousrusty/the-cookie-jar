"""The inventory against the repository's own files, and what the registries add to it."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest
from fakes import REPO, Network, clone, project

from project_dashboard import sbom
from project_dashboard.collect import manifests, registries
from project_dashboard.collect.git import Checkout
from project_dashboard.collect.http import Fetcher, RawReply
from project_dashboard.collect.journal import Journal
from project_dashboard.model import Dependency, Origin, Snapshot


def package(name: str = "thing", version: str = "1.0", **changes: Any) -> Dependency:
    values: dict[str, Any] = {
        "id": f"pypi:{name}@addon/requirements.txt",
        "name": name,
        "ecosystem": "PyPI",
        "category": "runtime",
        "direct": True,
        "declared": f"=={version}" if version else ">=1.0",
        "resolved": version,
        "parents": ["bridge/requirements.txt"],
        "usage": "",
        "usage_source": "",
        "origin": Origin("git.files", "https://github.com/x"),
        "pinned": "hash" if version else "range",
        "shipped": True,
    }
    return Dependency(**{**values, **changes})


# --- Reading the files ----------------------------------------------------------------


@pytest.fixture(scope="module")
def inventory() -> list[Dependency]:
    return manifests.collect(Checkout(REPO), project())


def test_every_pin_of_the_app_image_is_in_the_inventory(inventory: list[Dependency]) -> None:
    text = (REPO / "addon" / "requirements.txt").read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([\w.-]+)==(\S+)", text, re.M))
    found = {d.name: d.resolved for d in inventory if d.id.endswith("@addon/requirements.txt")}
    assert found == pins and pins
    assert all(d.shipped and d.pinned == "hash" for d in inventory if d.name in pins and d.resolved
               and d.id.endswith("@addon/requirements.txt"))  # fmt: skip


def test_the_lock_says_what_is_direct_and_who_brings_the_rest(inventory: list[Dependency]) -> None:
    locked = {d.name: d for d in inventory if d.id.endswith("@addon/requirements.txt")}
    assert locked["aiohttp"].direct
    assert set(locked["aiohttp"].parents) == {
        "bridge/requirements.txt",
        "receiver/requirements.txt",
    }
    assert not locked["multidict"].direct
    assert set(locked["multidict"].parents) == {"aiohttp", "yarl"}


def test_every_action_and_base_image_is_in_the_inventory(inventory: list[Dependency]) -> None:
    named = set()
    for path in (REPO / ".github").rglob("*.yml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            used = re.search(r"^\s*(?:- )?uses:\s*([\w.-]+/[\w./-]+)@", line)
            if used:
                named.add(used.group(1))
    assert {d.name for d in inventory if d.ecosystem == "GitHub Actions"} == named
    for path in ("addon/Dockerfile", "bridge/Dockerfile"):
        text = (REPO / path).read_text(encoding="utf-8")
        images = re.findall(r"^FROM ([^\s:@]+)", text, re.M)
        assert [d.name for d in inventory if d.id.endswith("@" + path) and d.category == "container"
                ] == images  # fmt: skip


def test_the_links_lead_to_the_line(inventory: list[Dependency]) -> None:
    for item in inventory:
        found = re.fullmatch(r".*/blob/dev/(.+?)#L(\d+)", item.origin.url)
        if found and item.ecosystem == "PyPI":
            lines = (REPO / found.group(1)).read_text(encoding="utf-8").splitlines()
            assert item.name in lines[int(found.group(2)) - 1].lower().replace("_", "-")


def test_a_service_whose_line_is_gone_is_not_shown_as_fact(tmp_path: Path) -> None:
    root = clone(tmp_path, {"README.md": "x"})
    services = [
        d for d in manifests.collect(Checkout(root), project()) if d.category == "external service"
    ]
    assert services and all(d.origin.verification == "inferred" and d.notes for d in services)


def test_no_manifest_gives_an_empty_inventory_and_no_error(tmp_path: Path) -> None:
    root = clone(tmp_path, {"README.md": "x"})
    found = manifests.collect(Checkout(root), project())
    assert [d for d in found if d.ecosystem != "Service"] == []


def test_unpinned_things_are_told_apart(tmp_path: Path) -> None:
    root = clone(
        tmp_path,
        {
            "bridge/Dockerfile": "FROM python:3.13-slim\n",
            ".github/workflows/a.yml": "steps:\n  - uses: a/b@v1\n  - uses: c/d@"
            + "0" * 40
            + " # v2.1\n",
        },
    )
    pinned = {d.name: d.pinned for d in manifests.collect(Checkout(root), project())}
    assert (pinned["python"], pinned["a/b"], pinned["c/d"]) == ("tag", "tag or branch", "commit")


def test_a_link_out_of_the_clone_is_not_read(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("aiohttp==1.0\n")
    folder = tmp_path / "clone"
    folder.mkdir()
    (folder / "requirements.txt").symlink_to(secret)
    clone(folder, {"README.md": "x"})
    assert Checkout(folder).text("requirements.txt") is None


def test_wishes_that_do_not_agree_are_reported() -> None:
    lock = package("aiohttp", "3.14.5")
    low = package("aiohttp", "", id="pypi:aiohttp@a.txt", declared=">=3.9,<4.0", parents=["a.txt"])
    old = package("aiohttp", "", id="pypi:aiohttp@b.txt", declared="<3.0", parents=["b.txt"])
    assert manifests.overlaps([lock, low])[0]["agree"] is True
    refused = manifests.overlaps([lock, low, old])[0]
    assert refused["agree"] is False and "b.txt" in refused["note"]
    two = package("aiohttp", "3.13.0", id="pypi:aiohttp@c.txt")
    assert manifests.overlaps([lock, two])[0]["note"] == "Pinned to more than one version."


# --- Registries -----------------------------------------------------------------------


def about(version: str = "1.0", **info: Any) -> dict[str, Any]:
    return {
        "info": {"version": version, "license_expression": "MIT", "classifiers": [], **info},
        "urls": [{"upload_time_iso_8601": "2026-12-01T00:00:00Z"}],
        "releases": {"1.0": [{"yanked": False}]},
        "vulnerabilities": [],
    }


def enrich(
    network: Network, rows: list[Dependency], folder: Path
) -> tuple[list[Dependency], dict[str, str]]:
    async def no_sleep(_: float) -> None:
        return None

    journal = Journal()
    fetch = Fetcher(network, folder / "cache", sleep=no_sleep)
    asyncio.run(registries.enrich(fetch, rows, project(), journal))
    return rows, {s.id: s.status for s in journal.all()}


ADVISORY = {
    "id": "GHSA-aaaa-bbbb-cccc",
    "aliases": ["CVE-2026-0001"],
    "summary": "A made-up defect",
    "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N"}],
    "database_specific": {"severity": "HIGH"},
    "affected": [
        {
            "package": {"name": "thing", "ecosystem": "PyPI"},
            "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "1.1"}]}],
        }
    ],
}


def test_osv_gives_the_severity_the_vector_and_the_correction(tmp_path: Path) -> None:
    network = Network(
        {
            "pypi.org/pypi/thing/json": about("1.1"),
            "api.osv.dev/v1/querybatch": {"results": [{"vulns": [{"id": ADVISORY["id"]}]}]},
            f"api.osv.dev/v1/vulns/{ADVISORY['id']}": ADVISORY,
        }
    )
    (item,), sources = enrich(network, [package()], tmp_path)
    assert (item.scan, item.update, sources["osv"]) == ("findings", "outdated", "ok")
    found = item.vulnerabilities[0]
    assert (found.severity, found.fixed_in) == ("high", ["1.1"])
    assert found.cvss.startswith("CVSS:3.1/") and found.aliases == ["CVE-2026-0001"]


def test_pypi_answers_when_osv_does_not(tmp_path: Path) -> None:
    listed = {"id": "PYSEC-1", "aliases": ["CVE-2026-2"], "fixed_in": ["1.2"], "link": "https://x"}
    network = Network(
        {
            "pypi.org/pypi/thing/json": about(),
            "pypi.org/pypi/thing/1.0/json": {**about(), "vulnerabilities": [listed]},
            "api.osv.dev/v1/querybatch": OSError("no route"),
        }
    )
    (item,), sources = enrich(network, [package()], tmp_path)
    assert item.scan == "findings" and item.vulnerabilities[0].severity == "unknown"
    assert "not given" in item.vulnerabilities[0].cvss
    assert sources["osv"] == "unavailable" and sources["pypi.advisories"] == "ok"


def test_silence_is_never_clean(tmp_path: Path) -> None:
    network = Network(otherwise=OSError("no route"))
    action = package("a/b", "2.0", ecosystem="GitHub Actions", id="action:a/b@x")
    wish = package("wish", "", id="pypi:wish@x")
    image = package("python", "3.13", ecosystem="Container", id="image:python@x")
    rows, sources = enrich(network, [package(), action, wish, image], tmp_path)
    assert [d.scan for d in rows] == ["unavailable", "unavailable", "not_scanned", "not_scanned"]
    assert all(d.scan_detail for d in rows)
    assert [d.update for d in rows] == ["unknown"] * 4
    assert sources["osv"] == "unavailable"


@pytest.mark.parametrize("answer", [{}, {"results": []}, {"results": "x"}])
def test_an_incomplete_answer_is_no_answer(answer: Any, tmp_path: Path) -> None:
    network = Network(
        {"pypi.org/pypi/thing/json": about(), "api.osv.dev/v1/querybatch": answer},
        otherwise=RawReply(503, {}, b""),
    )
    (item,), _ = enrich(network, [package()], tmp_path)
    assert item.scan == "unavailable"


def test_an_old_clean_answer_is_stale(tmp_path: Path) -> None:
    item = package(scan="clean", scan_detail="OSV, asked about version 1.0 at 2026-01-01T00:00:00Z")
    registries._age(item, project())
    assert item.scan == "stale"


def test_withdrawn_inactive_and_quiet_packages_are_told(tmp_path: Path) -> None:
    gone = about()
    gone["releases"]["1.0"][0]["yanked"] = True
    quiet = about(classifiers=["Development Status :: 7 - Inactive"])
    old = about()
    old["urls"][0]["upload_time_iso_8601"] = "2020-01-01T00:00:00Z"
    network = Network(
        {
            "pypi.org/pypi/gone/json": gone,
            "pypi.org/pypi/quiet/json": quiet,
            "pypi.org/pypi/old/json": old,
        }
    )
    rows, _ = enrich(network, [package("gone"), package("quiet"), package("old")], tmp_path)
    assert rows[0].update == "unsupported"
    assert rows[1].maintenance.startswith("inactive")
    assert rows[2].maintenance.startswith("no release for")


# --- SBOM -----------------------------------------------------------------------------


def test_the_sbom_names_everything_once_and_every_reference_resolves(
    inventory: list[Dependency],
) -> None:
    snapshot = Snapshot("2026-12-28T00:00:00Z", "abc", {"repository": "a/b", "name": "x"}, {}, [])
    snapshot.dependencies = inventory
    bill = sbom.build(snapshot)
    refs = [c["bom-ref"] for c in bill["components"]]
    assert (bill["bomFormat"], bill["specVersion"]) == ("CycloneDX", "1.6")
    assert len(refs) == len(set(refs)) == len([d for d in inventory if d.ecosystem != "Service"])
    known = {*refs, bill["metadata"]["component"]["bom-ref"]}
    assert all(e["ref"] in known and set(e["dependsOn"]) <= known for e in bill["dependencies"])
    below = {e["ref"]: e["dependsOn"] for e in bill["dependencies"]}
    lock = "@addon/requirements.txt"
    assert f"pypi:multidict{lock}" in below[f"pypi:aiohttp{lock}"]
    purls = {
        c["name"]: c.get("purl", "") for c in bill["components"] if c["bom-ref"].endswith(lock)
    }
    assert re.fullmatch(r"pkg:pypi/aiohttp@[\d.]+", purls["aiohttp"])
    assert sbom.build(snapshot)["serialNumber"] == bill["serialNumber"]
