"""Is the project in good order? Counted, never scored.

Each check states a rule and the evidence. A check whose evidence is missing is "not
known", which is not a pass. There is no total mark: twelve unlike things do not add
up to a number, and one failure can matter more than eleven passes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..collect.journal import Journal
from ..model import CiSummary, Dependency, HealthCheck, Origin, Pull, Result, Workflow
from ..settings import Project


def checks(
    trunk: CiSummary,
    release: CiSummary,
    dependencies: list[Dependency],
    pulls: list[Pull],
    workflows: list[Workflow],
    recurring: list[dict[str, Any]],
    protections: list[dict[str, str]],
    project: Project,
    journal: Journal,
) -> list[HealthCheck]:
    result: list[HealthCheck] = []

    def add(
        name: str, label: str, outcome: tuple[Result, str], rule: str, link: str, source: str
    ) -> None:
        result.append(HealthCheck(name, label, outcome[0], outcome[1], rule, link, Origin(source)))

    for name, summary in ((project.trunk, trunk), (project.release_branch, release)):
        add(
            f"ci-{name}",
            f"Checks on {name}",
            _ci(summary),
            "Pass: every check that the branch's rules require has reported success on its newest "
            "commit, and none has failed.",
            "#/ci",
            "github.actions",
        )

    shipped = [d for d in dependencies if d.shipped and d.ecosystem == "PyPI" and d.resolved]
    add(
        "shipped-vulnerabilities",
        "Known vulnerabilities in what ships",
        _scan(shipped),
        "Pass: an advisory source answered for every locked Python package of the app image and "
        "named nothing. System packages of the image are scanned in CI, not here.",
        "#/dependencies?shipped=yes",
        "osv" if journal.ok("osv") else "pypi.advisories",
    )
    pinned = [d for d in dependencies if d.ecosystem in {"GitHub Actions", "Container"}]
    loose = [d.name for d in pinned if d.pinned not in {"commit", "digest"}]
    add(
        "pins",
        "Actions and images pinned to their content",
        ("unknown", "None were found.")
        if not pinned
        else ("warn", f"{len(loose)} of {len(pinned)} are not: {', '.join(loose)}.")
        if loose
        else ("pass", f"All {len(pinned)} are."),
        "Pass: every action names a commit and every image a digest.",
        "#/dependencies",
        "git.files",
    )

    states = {p["name"]: p["state"] for p in protections}
    for name, wanted in (
        ("Secret scanning", ("Secret scanning", "Push protection for secrets")),
        ("Dependabot alerts", ("Dependabot alerts",)),
        ("Code scanning alerts", ("Code scanning alerts",)),
    ):
        add(
            name.lower().replace(" ", "-"),
            name,
            _setting([states.get(w, "not known") for w in wanted]),
            "Pass: GitHub says that it is on."
            if name == "Secret scanning"
            else "Pass: GitHub could be asked and lists no open alert.",
            "#/security",
            "github.repository",
        )

    failing = [r for r in recurring if not (r["passed_since"] or r["by_design"])]
    add(
        "recurring",
        "No job keeps failing",
        ("unknown", "The runs could not be read.")
        if not journal.ok("github.actions")
        else ("fail", "; ".join(f"{r['workflow']}: {r['job']}" for r in failing) + ".")
        if failing
        else ("pass", "No job has failed repeatedly without passing since."),
        f"Fail: a job failed at the same step in {project.thresholds.recurring_failures} or more "
        "runs that were read, and its workflow has not passed since.",
        "#/ci",
        "github.actions",
    )

    known: Callable[[str], bool] = journal.ok
    opened = [p for p in pulls if p.state == "open"]
    stuck = [p for p in opened if {"stale", "merge conflicts", "CI failing"} & set(p.groups)]
    add(
        "pulls",
        "Open pull requests can move",
        ("unknown", "The pull requests could not be read.")
        if not known("github.pulls")
        else ("warn", ", ".join(f"#{p.number}" for p in stuck) + " are stale, conflict or fail.")
        if stuck
        else ("pass", f"{len(opened)} open; none is stale, in conflict or failing."),
        f"Warn: an open pull request is untouched for {project.thresholds.stale_pull_days} days, "
        "conflicts with its target, or fails a check.",
        "#/pulls",
        "github.pulls",
    )

    unregistered = [w.name for w in workflows if w.registered is False]
    add(
        "workflows",
        "Every workflow has run",
        ("unknown", "The workflows could not be read.")
        if not known("github.actions")
        else ("warn", f"Never run: {', '.join(unregistered)}.")
        if unregistered
        else ("pass", f"All {len(workflows)} have."),
        "Warn: a workflow file exists that GitHub has never run.",
        "#/ci",
        "github.actions",
    )
    return result


def _ci(summary: CiSummary) -> tuple[Result, str]:
    if summary.state == "passing":
        return "pass", f"{summary.passed} checks passed or were skipped by design; none failed."
    if summary.state == "failing":
        return "fail", "Failed: " + ", ".join(c.name for c in summary.failing) + "."
    if summary.state == "pending":
        return "warn", f"{summary.pending} checks are still running."
    if summary.state == "incomplete":
        return "warn", "Not reported: " + ", ".join(summary.missing_required) + "."
    return "unknown", "No result could be read for its newest commit."


def _scan(rows: list[Dependency]) -> tuple[Result, str]:
    if not rows:
        return "unknown", "No locked package was found."
    bad = [d.name for d in rows if d.scan == "findings"]
    if bad:
        return "fail", f"Advisories name {', '.join(bad)}."
    unsure = [d.name for d in rows if d.scan != "clean"]
    if unsure:
        return "unknown", f"No current answer for {len(unsure)} of {len(rows)} packages."
    return "pass", f"{len(rows)} locked packages were looked up; none is named in an advisory."


def _setting(states: list[str]) -> tuple[Result, str]:
    if "off" in states:
        return "fail", "It is switched off, in whole or in part."
    if "not known" in states:
        return "unknown", "This credential may not read it."
    alerts = [s for s in states if s.endswith("open") and s != "0 open"]
    if alerts:
        return "fail", f"{alerts[0]}."
    return "pass", "On." if states[0] == "on" else "None is open."
