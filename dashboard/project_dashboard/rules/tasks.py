"""The two work queues, and what is going on now.

Who gets a task:

* **Me** (the owner): what needs a person's authority, hands or account. Merging and
  promoting, decisions, settings, legal sign-off, tests on a device.
* **Claude**: everything else, however hard it is.

A source that names the owner decides. Every task keeps its source, and says when its
acceptance criteria are the dashboard's own because the source has none.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from .. import clock
from ..model import (
    Branch,
    Finding,
    Issue,
    Origin,
    Owner,
    Priority,
    Pull,
    RoadmapItem,
    Step,
    Task,
    Workflow,
    WorkItem,
)
from ..settings import Project
from .records import by_claude

RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
STATES = {"in progress": 0, "ready": 1, "blocked": 2, "backlog": 3, "completed": 4}
NOTHING_YET = re.compile(r"^Nothing yet\b", re.I)


def build(
    steps: list[Step],
    answers: dict[str, dict[str, str]],
    pulls: list[Pull],
    issues: list[Issue],
    roadmap: list[RoadmapItem],
    findings: list[Finding],
    hardware: list[dict[str, str]],
    next_release: str,
    released: set[str],
    project: Project,
    moment: datetime,
) -> list[Task]:
    tasks = [
        *_from_order(steps, answers, moment),
        *_from_pulls(pulls, steps, project),
        *_from_issues(issues, project),
        *_from_roadmap(roadmap),
        *_from_findings(findings),
        *_from_hardware(hardware, next_release, f"v{next_release}" in released, steps, project),
    ]
    ids = {t.id for t in tasks}
    for task in tasks:
        for override in project.overrides:
            if override.task == task.id:
                task.owner = override.owner or task.owner  # type: ignore[assignment]
                task.priority = override.priority or task.priority  # type: ignore[assignment]
                task.priority_reason += f" Corrected in project.toml: {override.reason}."
        task.depends_on = [d for d in task.depends_on if d in ids or d.startswith("#")]
    return sorted(tasks, key=lambda t: (RANK[t.priority], STATES[t.status], t.id))


def _from_order(
    steps: list[Step], answers: dict[str, dict[str, str]], moment: datetime
) -> list[Task]:
    tasks = []
    first = next((s.release for s in steps if not s.done), "")
    for step in steps:
        if step.done:
            continue
        # "Nothing yet": the pull request does not exist, and opening it is Claude's.
        prepare = NOTHING_YET.match(step.todo) is not None
        owner: Owner = "claude" if prepare else "me"
        now = step.release == first
        early = clock.parse(step.not_before)
        waits = bool(step.waiting_for) or (early is not None and early > moment)
        priority: Priority = "high" if now else "medium"
        reason = (
            f"It is part of {step.release or 'the next release'}, the release in hand."
            if now
            else f"It belongs to {step.release}, after the release in hand."
        )
        title = re.sub(r"\s*\(number follows\)", "", step.title)
        if prepare:
            title = re.sub(r"^Merge ", "Open the pull request for ", title)
        tasks.append(
            Task(
                id=f"ORDER-{step.id}",
                title=title,
                owner=owner,
                priority=priority,
                priority_reason=reason,
                status="blocked" if waits else "ready",
                readiness="waiting" if waits else "actionable",
                description=step.todo or step.title,
                reason="The order of work lists it. Merging and promoting are the owner's to do."
                if owner == "me"
                else "The order of work lists it as written but not opened.",
                acceptance=f"#{step.pull} is merged."
                if step.pull
                else "The pull request is open, with its checks passed."
                if prepare
                else "The step is marked as done in the order of work.",
                acceptance_stated=False,
                next_action=step.todo,
                origin=step.origin,
                depends_on=[f"ORDER-{w}" for w in step.waiting_for],
                related=[f"#{step.pull}"] if step.pull else [],
            )
        )
    by_id = {s.id: s for s in steps}
    for name, answer in answers.items():
        # 👀 means "can you look into this", and stays open until it is answered.
        if answer["signal"] == "look" and answer["from"] == "me":
            title = by_id[name].title if name in by_id else name
            tasks.append(
                Task(
                    id=f"ASK-{name}",
                    title=f"Answer the owner's question about: {title}",
                    owner="claude",
                    priority="high",
                    priority_reason="The owner asked and is waiting.",
                    status="ready",
                    readiness="actionable",
                    description="The owner marked this step with 👀: look into it and report.",
                    reason="It has no answer yet.",
                    acceptance="An answer is under the order of work.",
                    acceptance_stated=False,
                    next_action="Look into it and answer.",
                    origin=Origin("github.order", answer["url"], answer["at"]),
                )
            )
    return tasks


def _from_pulls(pulls: list[Pull], steps: list[Step], project: Project) -> list[Task]:
    ordered = {s.pull for s in steps if not s.done}
    tasks = []
    for pull in pulls:
        if pull.state != "open":
            continue
        broken = {"CI failing", "merge conflicts", "changes requested"} & set(pull.groups)
        if broken:
            tasks.append(
                _pull_task(
                    pull,
                    "claude",
                    f"Repair #{pull.number}: {', '.join(sorted(broken))}",
                    "high",
                    "It cannot be merged until this is done.",
                )
            )
        elif pull.draft and by_claude(pull, project):
            tasks.append(
                _pull_task(
                    pull,
                    "claude",
                    f"Finish #{pull.number}: {pull.title}",
                    "medium",
                    "It is an open draft.",
                )
            )
        elif pull.number not in ordered:
            tasks.append(
                _pull_task(
                    pull,
                    "me",
                    f"Decide on #{pull.number}: {pull.title}",
                    "medium",
                    "It is ready and is not in the order of work.",
                )
            )
    return tasks


def _pull_task(pull: Pull, owner: Owner, title: str, priority: Priority, why: str) -> Task:
    waits = any("Stays a draft until" in a for a in pull.actions)
    return Task(
        id=f"PR-{pull.number}",
        title=title,
        owner=owner,
        priority=priority,
        priority_reason=why,
        status="blocked" if waits else "in progress" if owner == "claude" else "ready",
        readiness="waiting" if waits else "actionable",
        description=pull.summary or pull.title,
        reason=why,
        acceptance="It is ready for review and every required check has passed."
        if owner == "claude"
        else "It is merged, or closed with a reason.",
        acceptance_stated=False,
        next_action=pull.actions[0] if pull.actions else "",
        origin=pull.origin,
        related=[f"#{pull.number}", *(f"#{n}" for n in pull.issues)],
    )


def _from_issues(issues: list[Issue], project: Project) -> list[Task]:
    tasks = []
    for issue in issues:
        if issue.state != "open" or "tracker" in issue.groups:
            continue
        # Anybody can open an issue in a public repository. What a stranger wrote is
        # for the owner to judge before it becomes work.
        human = not issue.trusted or "awaiting human input" in issue.groups
        unclear = "No acceptance criteria." in issue.notes
        ranked = issue.priority in RANK
        tasks.append(
            Task(
                id=f"ISSUE-{issue.number}",
                title=f"{'Decide on' if human else 'Resolve'} #{issue.number}: {issue.title}",
                owner="me" if human else "claude",
                priority=issue.priority if ranked else "medium",  # type: ignore[arg-type]
                priority_reason="From its label." if ranked else "It has no priority label.",
                status="blocked" if "blocked" in issue.groups else "ready",
                readiness="needs clarification" if unclear else "actionable",
                description=issue.title,
                reason="It is open."
                if issue.trusted
                else "Somebody outside the project opened it, and it has not been accepted yet.",
                acceptance="See the issue."
                if not unclear
                else "The issue is closed by a merged pull request with a test for it.",
                acceptance_stated=not unclear,
                next_action="Say whether it is accepted."
                if human
                else "Agree on when it is done."
                if unclear
                else "Start.",
                origin=issue.origin,
                related=[f"#{issue.number}", *(f"#{n}" for n in issue.pulls)],
            )
        )
    return tasks


def _from_roadmap(roadmap: list[RoadmapItem]) -> list[Task]:
    tasks = []
    for item in roadmap:
        if item.commitment in {"done", "proposed"} or item.overtaken:
            continue
        decision = item.status == "open decision"
        deferred = item.commitment == "deferred"
        started = item.status == "in progress"
        unclear = bool(re.search(r"\(design\)|decide whether|Needs its own decision", item.detail))
        priority: Priority = (
            "low" if deferred else "high" if decision and "beta" in item.trigger else "medium"
        )
        tasks.append(
            Task(
                id=item.id,
                title=("Decide: " if decision else "") + item.title,
                owner=item.owner,
                priority=priority,
                priority_reason="The roadmap parks it behind a trigger."
                if deferred
                else f"An open decision. {item.trigger}."
                if decision
                else f"The roadmap says “{item.status}”.",
                status="blocked"
                if deferred
                else "in progress"
                if started
                else "ready"
                if decision
                else "backlog",
                readiness="waiting"
                if deferred
                else "needs clarification"
                if unclear
                else "actionable",
                description=item.detail + (f" Checked: {item.checked}" if item.checked else ""),
                reason=f"Roadmap, “{item.section}”.",
                acceptance="The decision is recorded in the roadmap or in a decision record."
                if decision
                else "A merged pull request marks the roadmap row as done, with its checks passed.",
                acceptance_stated=False,
                next_action=f"Waits for: {item.trigger}."
                if deferred and item.trigger
                else "Decide, and have it recorded."
                if decision
                else "Continue the part that is open."
                if started
                else "Write the decision record first."
                if unclear
                else "Open a pull request.",
                origin=item.origin,
            )
        )
    return tasks


def _from_findings(findings: list[Finding]) -> list[Task]:
    tasks = []
    for finding in findings:
        if finding.status in {"accepted", "planned"} or (
            finding.severity == "info" and finding.owner == "claude"
        ):
            continue
        changing = re.findall(r"#\d+", finding.status_note)
        priority: Priority = (
            finding.severity  # type: ignore[assignment]
            if finding.severity in RANK
            else "medium"
            if finding.severity == "unknown"
            else "low"
        )
        tasks.append(
            Task(
                id=finding.id,
                title=finding.title,
                owner=finding.owner,
                priority=priority,
                priority_reason=f"The finding's severity is {finding.severity}.",
                status="ready",
                readiness="needs clarification"
                if finding.id.startswith(("FIND-quiet", "FIND-unmentioned"))
                else "actionable",
                description=finding.remediation,
                reason=finding.evidence,
                acceptance="The dashboard no longer reports the finding.",
                acceptance_stated=False,
                next_action=f"First see whether {', '.join(changing)} resolves it: "
                "it changes the same file."
                if changing
                else finding.remediation,
                origin=finding.origin,
                related=changing,
            )
        )
    return tasks


def _from_hardware(
    record: list[dict[str, str]],
    next_release: str,
    published: bool,
    steps: list[Step],
    project: Project,
) -> list[Task]:
    """The list for a real device: for the release in hand, unless it is on record."""
    if not record or not next_release:
        return []
    if any(next_release in row.get("Release", "") for row in record):
        return []
    last = record[-1]
    open_cells = [k for k, v in last.items() if v == "not tested"]
    return [
        Task(
            id=f"HARDWARE-{next_release}",
            title=f"Go through the list for a real Biscuit with {next_release}",
            owner="me",
            priority="high",
            priority_reason="Only a person with the device can do it.",
            status="ready" if published else "blocked",
            readiness="actionable" if published else "waiting",
            description="Eight steps, about 30 minutes, and a two-hour scan that runs by itself.",
            reason=f"No run is on record for {next_release}. The last one ({last['Release']}) left "
            f"{len(open_cells)} steps untested. The page asks for it when a release changes how "
            "the app talks to a Biscuit.",
            acceptance="A line for the release is in the record, each step passed, failed or "
            "“not tested”.",
            acceptance_stated=True,
            next_action="Follow the page, then send the result."
            if published
            else f"Waits until {next_release} is published and installed.",
            depends_on=[
                f"ORDER-{s.id}" for s in steps if not s.done and next_release.endswith(s.release)
            ][-1:]
            if not published
            else [],
            origin=Origin("git.files", project.file_url(project.hardware)),
        )
    ]


# --- In progress -------------------------------------------------------------------


def in_progress(
    pulls: list[Pull],
    issues: list[Issue],
    branches: list[Branch],
    workflows: list[Workflow],
    roadmap: list[RoadmapItem],
    steps: list[Step],
    tree: dict[str, Any],
    project: Project,
    moment: datetime,
) -> list[WorkItem]:
    order = {s.pull: s for s in steps if s.pull}
    titles = {s.id: s.title for s in steps}
    items = []
    for pull in pulls:
        if pull.state != "open":
            continue
        step = order.get(pull.number)
        items.append(
            WorkItem(
                id=f"PR-{pull.number}",
                title=pull.title,
                status="stale" if "stale" in pull.groups else "draft" if pull.draft else "open",
                owner=f"Claude, for {pull.author}" if by_claude(pull, project) else pull.author,
                confirmed=True,
                basis="An open pull request."
                + (
                    " The branch name says that Claude opened it."
                    if by_claude(pull, project)
                    else ""
                ),
                origin=pull.origin,
                pull=pull.number,
                branch=pull.source_branch,
                last_activity=pull.updated_at,
                ci=pull.ci.state,
                prerequisites=[titles[w] for w in step.waiting_for] if step else [],
                blockers=[a for a in pull.actions if a.startswith(("Resolve", "Correct"))],
                next_action=pull.actions[0] if pull.actions else "",
            )
        )
    for issue in issues:
        if "in progress" in issue.groups and issue.state == "open":
            items.append(
                WorkItem(
                    f"ISSUE-{issue.number}", issue.title, "in progress",
                    ", ".join(issue.assignees) or "nobody named", True,
                    "Its label, or an open pull request that closes it.", issue.origin,
                    last_activity=issue.updated_at,
                )
            )  # fmt: skip
    for branch in branches:
        idle = clock.days_since(branch.last_commit_at, moment)
        if branch.state == "unlinked" and idle is not None:
            items.append(
                WorkItem(
                    f"BRANCH-{branch.name}", branch.last_message or branch.name, "unconfirmed",
                    branch.last_author, False,
                    f"A branch without a pull request, with a commit {idle} days ago.",
                    branch.origin, branch=branch.name, last_activity=branch.last_commit_at,
                    next_action="Open a pull request, or delete the branch.",
                )
            )  # fmt: skip
    for workflow in workflows:
        for run in workflow.history:
            if run.state == "running":
                items.append(
                    WorkItem(
                        f"RUN-{run.id}", f"{workflow.name}: {run.title}", "running", run.branch,
                        True, "A workflow that is running.", run.origin, pull=run.pull,
                        branch=run.branch, last_activity=run.started_at, ci="pending",
                    )
                )  # fmt: skip
    for item in roadmap:
        if item.status == "in progress" and not item.overtaken:
            items.append(
                WorkItem(
                    item.id, item.title, "in progress, by the roadmap",
                    "you" if item.owner == "me" else "Claude", False,
                    "The roadmap says so. No open pull request is linked to the row.",
                    item.origin, next_action="Check that the row is still right.",
                )
            )  # fmt: skip
    if tree.get("changed_count"):
        items.append(
            WorkItem(
                "TREE", f"{tree['changed_count']} files changed in the local clone",
                "not committed", "whoever works in this clone", True,
                f"git status, on {tree.get('branch')}.", Origin("git.files"),
                branch=str(tree.get("branch") or ""), last_activity=str(tree.get("read_at") or ""),
            )
        )  # fmt: skip
    return items
