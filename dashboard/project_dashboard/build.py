"""One collection: read the sources, work out the rest, return a snapshot."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any

import aiohttp

from . import clock, normalise
from .collect import documents, github, manifests, registries
from .collect.credentials import authorise_with
from .collect.git import Checkout
from .collect.http import AiohttpTransport, Fetcher, Transport, write_private
from .collect.journal import Journal
from .model import SCHEMA_VERSION, CiSummary, Dependency, Snapshot
from .rules import findings, health, records, tasks
from .settings import Project, Settings

LOG = logging.getLogger("project_dashboard.build")


async def collect(root: Path, project: Project, settings: Settings) -> Snapshot:
    async with aiohttp.ClientSession(trust_env=True) as session:
        return await collect_with(AiohttpTransport(session), root, project, settings)


async def collect_with(
    transport: Transport, root: Path, project: Project, settings: Settings
) -> Snapshot:
    journal = Journal()
    fetch = Fetcher(
        transport,
        settings.state_dir / "cache",
        authorise_with(settings.github, project.repository, transport),
    )
    moment = clock.now()
    checkout = Checkout(root)
    tree = checkout.describe(journal)

    data = await github.collect(fetch, project, journal)
    head = next((b["commit"]["sha"] for b in data.branches or [] if b["name"] == project.trunk), "")
    if head and tree["commit"] and checkout.git("merge-base", head, "HEAD") != head:
        journal.partly(
            "git.files",
            f"The clone does not hold the newest commit of {project.trunk}. Dependencies, "
            "workflows and documents are read from it and may be behind GitHub: pull first.",
        )
    dependencies = manifests.collect(checkout, project)
    await registries.enrich(fetch, dependencies, project, journal)
    fetch.prune()

    roadmap = documents.roadmap(checkout, project, journal)
    pulls = normalise.pulls(data)
    issues = normalise.issues(data)
    raw_steps, problem = documents.order(data.issues or [], project.order_issue)
    answers = documents.replies(data.replies or [])
    order_issue = next((i for i in issues if i.number == project.order_issue), None)
    steps = documents.steps(
        raw_steps,
        answers,
        {p.number for p in pulls if p.state == "merged"},
        order_issue.origin.url if order_issue else "",
        order_issue.updated_at if order_issue else "",
    )
    records.classify_pulls(pulls, steps, project, moment)
    records.classify_issues(issues, pulls, project, moment)
    branches = normalise.branches(data, project)
    records.classify_branches(branches, pulls, project, moment)
    releases = normalise.releases(data)
    workflows = normalise.workflows(data, checkout, project)
    recurring = records.recurring_failures(workflows, project)
    protections = findings.protections(data, project)
    found = findings.collect(
        checkout,
        data,
        dependencies,
        manifests.without_reference(checkout, dependencies),
        workflows,
        recurring,
        branches,
        pulls,
        releases,
        roadmap,
        project,
    )
    ci = {name: _branch_ci(data, name) for name in project.promotion}
    version = _version(checkout)
    upcoming = _next_release(checkout, steps)
    snapshot = Snapshot(
        generated_at=clock.stamp(moment),
        collector_commit=str(tree["commit"]),
        project=_project(data, project, version, upcoming, ci, problem),
        thresholds={
            f.name: getattr(project.thresholds, f.name) for f in fields(project.thresholds)
        },
        sources=[],
        pulls=pulls,
        issues=issues,
        branches=branches,
        commits=normalise.commits(data, project),
        contributors=[
            {
                "name": str(c.get("login") or "unknown"),
                "commits": int(c.get("contributions") or 0),
                "automated": str(c.get("type")) == "Bot",
            }
            for c in data.contributors or []
        ],
        releases=releases,
        workflows=workflows,
        recurring=recurring,
        gates=[
            {"name": gate, "workflows": [w.name for w in workflows if gate in w.gates]}
            for gate, _ in normalise.GATES
        ],
        dependencies=dependencies,
        overlaps=manifests.overlaps(dependencies),
        single_points=_single_points(dependencies, project),
        findings=found,
        protections=protections,
        roadmap=roadmap,
        steps=steps,
        programme=documents.programme(checkout, project, journal),
        risks=documents.risks(checkout, project, journal),
        work=tasks.in_progress(
            pulls, issues, branches, workflows, roadmap, steps, tree, project, moment
        ),
        tasks=tasks.build(
            steps,
            answers,
            pulls,
            issues,
            roadmap,
            found,
            documents.hardware_record(checkout, project),
            upcoming,
            {r.tag for r in releases if not r.draft},
            project,
            moment,
        ),
        working_tree=tree,
    )
    _lifecycles(dependencies, project)
    snapshot.health = health.checks(
        ci[project.trunk],
        ci[project.release_branch],
        dependencies,
        pulls,
        workflows,
        recurring,
        protections,
        project,
        journal,
    )
    snapshot.sources = journal.all()
    return snapshot


def _branch_ci(data: github.GitHubData, name: str) -> CiSummary:
    head = next((b["commit"]["sha"] for b in data.branches or [] if b["name"] == name), "")
    return normalise.ci_summary(data.checks.get(head), normalise.required_checks(data, name), False)


def _version(checkout: Checkout) -> str:
    try:
        return str(json.loads(checkout.text(".release-please-manifest.json") or "")["."])
    except (ValueError, KeyError, TypeError):
        return ""


def _next_release(checkout: Checkout, steps: list[Any]) -> str:
    """The version of the release in hand: from the order's label, on the current base."""
    label = next((s.release for s in steps if not s.done and s.release), "")
    base = re.match(r"\d+\.\d+\.\d+", _version(checkout))
    return f"{base.group(0)}-{label}" if label and base else label


def _project(
    data: github.GitHubData,
    project: Project,
    version: str,
    upcoming: str,
    ci: dict[str, CiSummary],
    order_problem: str,
) -> dict[str, Any]:
    about = data.repository or {}
    return {
        "name": "The Cookie Jar",
        "repository": project.repository,
        "url": project.web,
        "description": str(about.get("description") or ""),
        "visibility": str(about.get("visibility") or "not known"),
        "licence": str((about.get("license") or {}).get("spdx_id") or "not known"),
        "version": version,
        "next_release": upcoming,
        "trunk": project.trunk,
        "release_branch": project.release_branch,
        "promotion": list(project.promotion),
        "human": project.human,
        "ci": {name: asdict(summary) for name, summary in ci.items()},
        "order_problem": order_problem,
        "order_url": f"{project.web}/issues/{project.order_issue}" if project.order_issue else "",
    }


def _single_points(dependencies: list[Dependency], project: Project) -> list[dict[str, str]]:
    result = [
        {"name": s.name, "why": s.single_point, "url": project.file_url(s.file)}
        for s in project.services
        if s.single_point
    ]
    for item in dependencies:
        users = [p for p in item.parents if p.startswith(("bridge/", "receiver/"))]
        if item.shipped and item.direct and len(users) > 1:
            result.append(
                {
                    "name": item.name,
                    "why": f"One package under {' and '.join(users)}: a defect in it reaches both "
                    "halves of the app.",
                    "url": item.origin.url,
                }
            )
    return result


def _lifecycles(dependencies: list[Dependency], project: Project) -> None:
    for item in dependencies:
        if item.ecosystem != "Container" or "python" not in item.name:
            continue
        cycle = re.match(r"\d+\.\d+", item.declared)
        for known in project.lifecycles:
            if known.product == "python" and cycle and cycle.group(0) == known.cycle:
                item.compatibility = (
                    f"Python {known.cycle}: security updates until {known.ends} ({known.source})"
                )
                ended = clock.parse(known.ends)
                if ended and ended < clock.now():
                    item.update = "unsupported"


# --- Kept between runs ----------------------------------------------------------------


def save(snapshot: Snapshot, state_dir: Path) -> bytes:
    content = encode(snapshot)
    write_private(state_dir / "snapshot.json", content)
    return content


def encode(snapshot: Snapshot) -> bytes:
    data = asdict(snapshot)
    for issue in data["issues"]:
        del issue["body"]  # read by the rules only; the page links to the issue
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


def load(state_dir: Path) -> bytes | None:
    """The last snapshot, if it is one that this version of the interface can read."""
    try:
        content = (state_dir / "snapshot.json").read_bytes()
        data = json.loads(content)
    except (OSError, ValueError):
        return None
    good = isinstance(data, dict) and data.get("schema") == SCHEMA_VERSION
    return content if good else None
