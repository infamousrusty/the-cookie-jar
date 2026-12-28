"""States and groups of pull requests, issues, branches and failing jobs."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime
from typing import Any

from .. import clock
from ..model import Branch, Issue, Pull, Step, Workflow
from ..settings import Project

ISSUE_GROUPS: tuple[tuple[str, set[str]], ...] = (
    ("bug", {"bug"}),
    ("feature request", {"feature", "feature request"}),
    ("enhancement", {"enhancement"}),
    ("documentation", {"documentation", "docs"}),
    ("security", {"security", "security-exception", "vulnerability"}),
    ("technical debt", {"technical debt", "tech-debt", "refactor"}),
    ("blocked", {"blocked"}),
    ("in progress", {"in progress"}),
    ("needs investigation", {"question", "needs investigation", "needs triage"}),
    ("awaiting human input", {"needs decision", "awaiting input"}),
    ("ready for implementation", {"ready", "help wanted", "good first issue"}),
)


def by_claude(pull: Pull, project: Project) -> bool:
    return pull.source_branch.startswith(project.claude_branch_prefix)


def classify_pulls(
    pulls: list[Pull], steps: list[Step], project: Project, moment: datetime
) -> None:
    order = {s.pull: s for s in steps if s.pull}
    names = {s.id: s for s in steps}
    for pull in pulls:
        if pull.state == "merged":
            recent = clock.days_since(pull.ended_at, moment)
            within = recent is not None and recent <= project.thresholds.recent_days
            pull.groups = ["merged", *(["recently merged"] if within else [])]
            continue
        if pull.state == "closed":
            pull.groups = ["closed without merging"]
            continue
        _classify_open(pull, order.get(pull.number), names, project, moment)


def _classify_open(
    pull: Pull, step: Step | None, names: dict[str, Step], project: Project, moment: datetime
) -> None:
    groups, actions = ["open"], []
    waiting = [names[w].title for w in step.waiting_for] if step else []
    human = False  # is the next move the owner's?
    idle = clock.days_since(pull.updated_at, moment)
    if idle is not None and idle >= project.thresholds.stale_pull_days:
        groups.append("stale")
        actions.append(f"Nothing has happened for {idle} days: carry on or close it.")
    if pull.mergeable == "conflicts":
        groups.append("merge conflicts")
        actions.append(f"Resolve the conflicts with {pull.target_branch}.")
    if pull.review == "changes_requested":
        groups.append("changes requested")
        actions.append("Answer the requested changes.")
    if pull.review == "approved":
        groups.append("approved")
    ci = pull.ci
    if ci.state == "failing":
        groups.append("CI failing")
        actions.append("Correct the failing checks: " + ", ".join(c.name for c in ci.failing) + ".")
    elif ci.state == "pending":
        groups.append("CI pending")
        actions.append("Wait for the running checks.")
    elif ci.state == "approval_required":
        groups.append("CI awaiting approval")
        actions.append("Approve and run the workflows: no check has run on this commit yet.")
        human = True
    elif ci.state == "incomplete":
        groups.append("CI incomplete")
        actions.append("Required checks have not reported: " + ", ".join(ci.missing_required) + ".")
    if pull.draft:
        groups.append("draft")
        actions.append(
            "Stays a draft until this is done: " + "; ".join(waiting) + "."
            if waiting
            else "Mark it ready for review when it is finished."
        )
    elif pull.mergeable != "conflicts" and pull.review != "changes_requested":
        groups.append("ready for review")
        human = human or ci.state == "passing"
        if ci.state == "passing" and pull.review != "approved":
            actions.append("Review it, then squash and merge.")
        elif ci.state == "passing":
            actions.append("Squash and merge.")
    if step and step.todo:
        actions.append("Order of work: " + step.todo)
    if human:
        groups.append("awaiting human review")
    elif not waiting and (by_claude(pull, project) or ci.state == "failing"):
        groups.append("awaiting Claude")
    pull.groups, pull.actions = groups, actions
    if ci.state == "failing" or pull.mergeable == "conflicts":
        pull.attention = "It cannot be merged as it is"
    elif human and not waiting:
        early = clock.parse(step.not_before) if step else None
        pull.attention = (
            f"It waits for you, not before {early:%d %B, %H:%M} UTC"
            if early and early > moment
            else "It waits for you"
        )
    elif "stale" in groups:
        pull.attention = "Nothing has happened for a while"


def classify_issues(
    issues: list[Issue], pulls: list[Pull], project: Project, moment: datetime
) -> None:
    open_issues = [i for i in issues if i.state == "open"]
    for issue in issues:
        labels = {label.lower() for label in issue.labels}
        issue.groups = [issue.state, *(g for g, words in ISSUE_GROUPS if labels & words)]
        ranked = [p for p in ("critical", "high", "medium", "low") if any(p in x for x in labels)]
        issue.priority = ranked[0] if ranked else "not set"
        linked = [p for p in pulls if issue.number in p.issues]
        issue.pulls = [p.number for p in linked]
        if issue.state != "open":
            continue
        if issue.number == project.order_issue:
            issue.groups.append("tracker")
            issue.notes.append(
                "Holds the order of work for the dashboard and the release status page. "
                "The checks for ordinary issues do not apply to it."
            )
            continue
        if any(p.state == "open" for p in linked) and "in progress" not in issue.groups:
            issue.groups.append("in progress")
        if any(p.state == "merged" for p in linked):
            issue.notes.append(
                "Potentially resolved: a merged pull request says that it closes it."
            )
        if not issue.assignees:
            issue.notes.append("No owner.")
        if not re.search(r"acceptance|- \[[ x]\]|done when|definition of done", issue.body, re.I):
            issue.notes.append("No acceptance criteria.")
        if re.search(r"(depends on|blocked by|after)\s+#\d+", issue.body, re.I):
            issue.notes.append("Depends on other work.")
        idle = clock.days_since(issue.updated_at, moment)
        if idle is not None and idle >= project.thresholds.stale_pull_days:
            issue.notes.append(f"Potentially stale: nothing for {idle} days.")
        twins = [o.number for o in open_issues if o is not issue and _alike(o.title, issue.title)]
        if twins:
            issue.notes.append("Possible duplicate of " + ", ".join(f"#{n}" for n in twins) + ".")


def _alike(one: str, other: str) -> bool:
    a, b = (set(re.findall(r"\w{3,}", t.lower())) for t in (one, other))
    return bool(a and b) and len(a & b) / len(a | b) >= 0.7


def classify_branches(
    branches: list[Branch], pulls: list[Pull], project: Project, moment: datetime
) -> None:
    latest: dict[str, Pull] = {}
    for pull in sorted(pulls, key=lambda p: (p.state == "open", p.number)):
        latest[pull.source_branch] = pull
    for branch in branches:
        if branch.name in project.promotion:
            branch.state = "permanent"
            branch.role = (
                "trunk"
                if branch.name == project.trunk
                else "release"
                if branch.name == project.release_branch
                else "promotion"
            )
            if branch.behind and branch.name != project.trunk:
                branch.note = (
                    f"{branch.behind} commits of {branch.compared_with} are not promoted yet."
                )
            continue
        if branch.name.startswith(("dependabot/", "release-please--")):
            branch.role = "automated"
        found = latest.get(branch.name)
        idle = clock.days_since(branch.last_commit_at, moment)
        if found and found.state == "open":
            branch.pull, branch.state = found.number, "active"
        elif found:
            branch.pull, branch.state = found.number, "leftover"
            how = "merged" if found.state == "merged" else "closed without merging"
            branch.note = f"#{found.number} was {how}, and the branch is still there."
        elif idle is not None and idle >= project.thresholds.stale_branch_days:
            branch.state = "stale"
            branch.note = f"No pull request, and no commit for {idle} days."
        else:
            branch.note = "No pull request. Whether somebody works on it is not known."


def recurring_failures(workflows: list[Workflow], project: Project) -> list[dict[str, Any]]:
    """Jobs that failed at the same step in several runs. Only runs whose jobs were read
    count; the number is a lower bound."""
    seen: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
    for workflow in workflows:
        for run in workflow.history:
            for job in run.failed_jobs:
                seen[(workflow.name, job["job"], job["step"])].append((run, workflow))
    result = []
    for (name, failed, step), rows in seen.items():
        if len(rows) < project.thresholds.recurring_failures:
            continue
        rows.sort(key=lambda r: r[0].started_at, reverse=True)
        newest, workflow = rows[0]
        after = [
            r for r in workflow.history if r.state == "passing" and r.started_at > newest.started_at
        ]
        by_design = next(
            (e for e in project.expected if e.workflow == name and step.startswith(e.step)), None
        )
        result.append(
            {
                "by_design": by_design.reason if by_design else "",
                "workflow": name,
                "job": failed,
                "step": step,
                "count": len(rows),
                "branches": sorted({r.branch for r, _ in rows}),
                "last_at": newest.started_at,
                "last_url": newest.origin.url,
                "passed_since": bool(after),
                "runs": [
                    {"url": r.origin.url, "at": r.started_at, "title": r.title} for r, _ in rows
                ],
            }
        )
    return sorted(result, key=lambda r: (bool(r["by_design"]), r["passed_since"], -r["count"]))
