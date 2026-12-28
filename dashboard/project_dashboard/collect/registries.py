"""What the package registries and advisory databases say about the dependencies.

Two advisory sources. OSV is asked about everything that has an exact version; it
gives severities and CVSS vectors. For Python packages PyPI's own advisory data is
the second source, used where OSV did not answer. A package that neither could be
asked about is "not scanned" or "unavailable", and never "clean".
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from typing import Any

from packaging.requirements import Requirement
from packaging.version import InvalidVersion, Version

from .. import clock
from ..model import Dependency, Severity, Source, Vulnerability
from ..settings import Project
from .http import GITHUB, OSV, PYPI, Fetcher, Reply, SourceError
from .journal import Journal

OSV_ECOSYSTEMS = {"PyPI": "PyPI", "GitHub Actions": "GitHub Actions"}


async def enrich(
    fetch: Fetcher, dependencies: list[Dependency], project: Project, journal: Journal
) -> None:
    await asyncio.gather(
        _pypi(fetch, dependencies, project, journal), _upstream(fetch, dependencies, journal)
    )
    await _advisories(fetch, dependencies, project, journal)


def _summarise(
    journal: Journal, source: Source, replies: list[Reply], failures: list[SourceError]
) -> None:
    if replies:
        source.retrieved_at = min(r.retrieved_at for r in replies)
        cached = any(r.freshness == "cached" for r in replies)
        source.freshness = "cached" if cached else "live"
        source.status = "partial" if failures or cached else "ok"
    else:
        source.status = "unavailable"
    if failures:
        asked, why = len(failures) + len(replies), failures[0].detail
        source.detail = f"{len(failures)} of {asked} questions had no answer ({why})."
    journal.add(source)


# --- PyPI: newest version, licence, age, and advisories for a fallback ----------


async def _pypi(
    fetch: Fetcher, dependencies: list[Dependency], project: Project, journal: Journal
) -> None:
    replies: list[Reply] = []
    failures: list[SourceError] = []
    groups: dict[str, list[Dependency]] = {}
    for item in dependencies:
        if item.ecosystem == "PyPI":
            groups.setdefault(item.name, []).append(item)

    async def one(name: str, rows: list[Dependency]) -> None:
        try:
            reply = await fetch.request("GET", f"https://{PYPI}/pypi/{name}/json")
        except SourceError as error:
            failures.append(error)
            return
        if not isinstance(reply.data, dict) or not isinstance(reply.data.get("info"), dict):
            failures.append(SourceError("unavailable", f"{PYPI}: answer of an unknown form"))
            return
        replies.append(reply)
        for item in rows:
            _apply_pypi(item, reply.data, project, clock.now())

    await asyncio.gather(*(one(n, r) for n, r in groups.items()))
    _summarise(
        journal,
        Source(
            "pypi",
            "Python packages: newest version, licence, age",
            "PyPI JSON API",
            url="https://pypi.org",
        ),
        replies,
        failures,
    )


def _apply_pypi(item: Dependency, data: Any, project: Project, moment: datetime) -> None:
    info = data["info"]
    item.latest = str(info.get("version") or "")
    item.licence = _licence(info)
    if not item.usage:
        item.usage = str(info.get("summary") or "")[:200]
        item.usage_source = "PyPI"
    python = str(info.get("requires_python") or "")
    if python:
        item.compatibility = f"Newest release needs Python {python}"
    uploads = sorted(str(f.get("upload_time_iso_8601") or "") for f in data.get("urls") or [])
    item.latest_released_at = uploads[-1] if uploads else ""
    age = clock.days_since(item.latest_released_at, moment)
    classifiers = " ".join(str(c) for c in info.get("classifiers") or [])
    if "Development Status :: 7 - Inactive" in classifiers:
        item.maintenance = "inactive, by its own classifier"
    elif age is not None:
        months = age // 30
        quiet = months >= project.thresholds.quiet_release_months
        item.maintenance = f"no release for {months} months" if quiet else "maintained"
    if any(bool(f.get("yanked")) for f in _files_of(data, item.resolved)):
        item.notes.append("The version in use was withdrawn from PyPI by its publisher.")
        item.update = "unsupported"
        return
    item.update = _compare(item)


def _files_of(data: Any, version: str) -> list[dict[str, Any]]:
    files = data.get("releases", {}).get(version, []) if version else []
    return [f for f in files if isinstance(f, dict)]


def _compare(item: Dependency) -> Any:
    try:
        latest = Version(item.latest)
        if item.resolved:
            return "current" if Version(item.resolved) >= latest else "outdated"
        if item.pinned == "range":
            wanted = Requirement("x" if item.declared == "any version" else f"x{item.declared}")
            return "current" if latest in wanted.specifier else "outdated"
    except InvalidVersion:
        pass
    return "unknown"


def _licence(info: dict[str, Any]) -> str:
    expression = str(info.get("license_expression") or "").strip()
    if expression:
        return expression
    text = str(info.get("license") or "").strip()
    if text and len(text) < 60 and "\n" not in text:
        return text
    named = [
        str(c).rsplit("::", 1)[1].strip()
        for c in info.get("classifiers") or []
        if str(c).startswith("License ::")
    ]
    return ", ".join(named) or "unknown"


# --- Newest release of actions and downloaded tools ------------------------------


async def _upstream(fetch: Fetcher, dependencies: list[Dependency], journal: Journal) -> None:
    replies: list[Reply] = []
    failures: list[SourceError] = []
    groups: dict[str, list[Dependency]] = {}
    for item in dependencies:
        if item.ecosystem == "GitHub Actions" and item.resolved:
            groups.setdefault("/".join(item.name.split("/")[:2]), []).append(item)
        elif item.ecosystem == "GitHub release":
            groups.setdefault(item.notes[0].split("github.com/")[1], []).append(item)

    async def one(name: str, rows: list[Dependency]) -> None:
        try:
            release, about = await asyncio.gather(
                fetch.github(f"repos/{name}/releases/latest"), fetch.github(f"repos/{name}")
            )
        except SourceError as error:
            failures.append(error)
            return
        if not isinstance(release.data, dict) or not isinstance(about.data, dict):
            failures.append(SourceError("unavailable", f"{GITHUB}: answer of an unknown form"))
            return
        replies.append(release)
        tag = re.search(r"\d+(?:\.\d+)+", str(release.data.get("tag_name") or ""))
        for item in rows:
            item.latest = tag.group(0) if tag else ""
            item.latest_released_at = str(release.data.get("published_at") or "")
            item.licence = str((about.data.get("license") or {}).get("spdx_id") or "unknown")
            item.maintenance = "archived" if about.data.get("archived") else "maintained"
            item.update = _compare(item) if item.latest else "unknown"

    await asyncio.gather(*(one(n, r) for n, r in groups.items()))
    if groups:
        _summarise(
            journal,
            Source(
                "github.upstream",
                "Actions and tools: newest release, licence, archived or not",
                "GitHub REST API",
                url=f"https://{GITHUB}",
            ),
            replies,
            failures,
        )


# --- Advisories --------------------------------------------------------------------


async def _advisories(
    fetch: Fetcher, dependencies: list[Dependency], project: Project, journal: Journal
) -> None:
    rows = [d for d in dependencies if d.ecosystem in OSV_ECOSYSTEMS and d.resolved]
    for item in dependencies:
        if item.ecosystem in OSV_ECOSYSTEMS and not item.resolved:
            item.scan_detail = "No exact version is declared, so there is nothing to look up."
        elif item.ecosystem not in OSV_ECOSYSTEMS and not item.scan_detail:
            item.scan_detail = "No advisory source that the dashboard reads covers this kind."
    answered: set[str] = set()
    source = Source("osv", "Known vulnerabilities, with CVSS", "OSV API", url="https://osv.dev")
    questions = [
        {
            "package": {"name": d.name, "ecosystem": OSV_ECOSYSTEMS[d.ecosystem]},
            "version": d.resolved,
        }
        for d in rows
    ]
    if questions:
        try:
            batch = await fetch.request(
                "POST", f"https://{OSV}/v1/querybatch", {"queries": questions}
            )
            results = batch.data.get("results") if isinstance(batch.data, dict) else None
            if not isinstance(results, list) or len(results) != len(rows):
                raise SourceError("unavailable", f"{OSV}: not one result for each question")
            await _read_osv(fetch, rows, results, batch)
            answered = {d.id for d in rows}
            _summarise(journal, source, [batch], [])
        except SourceError as error:
            _summarise(journal, source, [], [error])
    await _read_pypi_advisories(fetch, [d for d in rows if d.id not in answered], journal)
    for item in rows:
        _age(item, project)


def _set(item: Dependency, found: list[Vulnerability], by: str, reply: Reply) -> None:
    item.vulnerabilities = sorted(found, key=lambda v: v.id)
    item.scan = "findings" if found else "clean"
    item.scan_detail = f"{by}, asked about version {item.resolved} at {reply.retrieved_at}"


def _age(item: Dependency, project: Project) -> None:
    at = item.scan_detail.rsplit(" at ", 1)[-1]
    moment = clock.parse(at)
    limit = project.thresholds.stale_data_hours * 3600
    if item.scan == "clean" and moment and (clock.now() - moment).total_seconds() > limit:
        item.scan = "stale"


async def _read_osv(
    fetch: Fetcher, rows: list[Dependency], results: list[Any], batch: Reply
) -> None:
    ids = {v["id"] for r in results for v in (r or {}).get("vulns", []) if "id" in v}
    details: dict[str, Any] = {}

    async def one(name: str) -> None:
        try:
            details[name] = (await fetch.request("GET", f"https://{OSV}/v1/vulns/{name}")).data
        except SourceError:
            details[name] = {}

    await asyncio.gather(*(one(i) for i in ids if re.fullmatch(r"[A-Za-z0-9._-]{3,80}", i)))
    for item, result in zip(rows, results, strict=True):
        found = [
            _from_osv(v["id"], details.get(v["id"], {}), item.name)
            for v in (result or {}).get("vulns", [])
        ]
        _set(item, _once(found), "OSV", batch)


def _once(found: list[Vulnerability]) -> list[Vulnerability]:
    """One entry for an advisory that is listed under several of its names."""
    kept: list[Vulnerability] = []
    for item in sorted(found, key=lambda v: not v.id.startswith("GHSA")):
        names = {item.id, *item.aliases}
        if not any(names & {k.id, *k.aliases} for k in kept):
            kept.append(item)
    return kept


def _from_osv(name: str, data: dict[str, Any], package: str) -> Vulnerability:
    fixed = [
        str(event["fixed"])
        for affected in data.get("affected") or []
        if (affected.get("package") or {}).get("name", "").lower() == package.lower()
        for span in affected.get("ranges") or []
        if span.get("type") != "GIT"
        for event in span.get("events") or []
        if "fixed" in event
    ]
    vector = next((str(s.get("score")) for s in data.get("severity") or []), "")
    word = str((data.get("database_specific") or {}).get("severity") or "").lower()
    words: dict[str, Severity] = {
        "critical": "critical",
        "high": "high",
        "moderate": "medium",
        "medium": "medium",
        "low": "low",
    }
    return Vulnerability(
        id=name,
        aliases=[str(a) for a in data.get("aliases") or []],
        summary=str(data.get("summary") or "")[:300],
        severity=words.get(word, "unknown"),
        cvss=vector or "not given",
        fixed_in=sorted(set(fixed)),
        url=f"https://osv.dev/vulnerability/{name}",
    )


async def _read_pypi_advisories(fetch: Fetcher, rows: list[Dependency], journal: Journal) -> None:
    replies: list[Reply] = []
    failures: list[SourceError] = []
    asked = [d for d in rows if d.ecosystem == "PyPI"]
    for item in rows:
        item.scan = "unavailable"
        item.scan_detail = "OSV did not answer, and no other source covers this kind."

    async def one(item: Dependency) -> None:
        try:
            reply = await fetch.request(
                "GET", f"https://{PYPI}/pypi/{item.name}/{item.resolved}/json"
            )
        except SourceError as error:
            failures.append(error)
            item.scan_detail = f"No advisory source answered ({error.detail})."
            return
        listed = reply.data.get("vulnerabilities") if isinstance(reply.data, dict) else None
        if not isinstance(listed, list):
            failures.append(SourceError("unavailable", f"{PYPI}: no advisory data in the answer"))
            item.scan_detail = "PyPI's answer held no advisory data."
            return
        replies.append(reply)
        found = [
            Vulnerability(
                id=str(v.get("id") or "unnamed"),
                aliases=[str(a) for a in v.get("aliases") or []],
                summary=str(v.get("summary") or v.get("details") or "")[:300],
                severity="unknown",
                cvss="not given by PyPI",
                fixed_in=[str(f) for f in v.get("fixed_in") or []],
                url=str(v.get("link") or ""),
            )
            for v in listed
            if not v.get("withdrawn")
        ]
        _set(item, _once(found), "PyPI advisory data", reply)

    await asyncio.gather(*(one(d) for d in asked))
    if asked:
        _summarise(
            journal,
            Source(
                "pypi.advisories",
                "Known vulnerabilities of Python packages, without CVSS",
                "PyPI JSON API",
                url="https://docs.pypi.org/api/json/",
            ),
            replies,
            failures,
        )
