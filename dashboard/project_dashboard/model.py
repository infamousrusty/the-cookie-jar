"""The records that everything above the collectors works with.

No name here comes from GitHub's API. Another forge or tracker needs a collector
and a normaliser, and nothing else.

Every record says where it is from (``Origin``); when and how that source was read
is on the source itself (``Source``), once, under the same id.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

SCHEMA_VERSION = 1

Freshness = Literal["live", "cached", "local", "none"]
SourceStatus = Literal["ok", "partial", "unavailable", "not_configured"]
# verified: the source says it. inferred: a rule of the dashboard concludes it.
Verification = Literal["verified", "inferred"]
ScanStatus = Literal["clean", "findings", "not_scanned", "unavailable", "stale"]
Owner = Literal["claude", "me"]
Priority = Literal["critical", "high", "medium", "low"]
Severity = Literal["critical", "high", "medium", "low", "info", "unknown"]
Result = Literal["pass", "warn", "fail", "unknown"]


@dataclass(frozen=True)
class Origin:
    source: str
    url: str = ""
    updated_at: str = ""
    verification: Verification = "verified"


@dataclass
class Source:
    id: str
    name: str
    method: str
    status: SourceStatus = "ok"
    detail: str = ""
    url: str = ""
    retrieved_at: str = ""
    freshness: Freshness = "none"


@dataclass
class Check:
    name: str
    state: Literal["passing", "failing", "pending", "skipped", "approval_required"]
    url: str = ""
    required: bool = False


@dataclass
class CiSummary:
    # incomplete: nothing failed, but a required check has not reported.
    state: Literal[
        "passing", "failing", "pending", "incomplete", "approval_required", "none", "unknown"
    ]
    passed: int = 0
    failed: int = 0
    pending: int = 0
    missing_required: list[str] = field(default_factory=list)
    failing: list[Check] = field(default_factory=list)


@dataclass
class Pull:
    number: int
    title: str
    author: str
    source_branch: str
    target_branch: str
    state: Literal["open", "merged", "closed"]
    draft: bool
    created_at: str
    updated_at: str
    ended_at: str
    head: str
    labels: list[str]
    origin: Origin
    review: Literal["none", "approved", "changes_requested", "commented", "unknown"] = "unknown"
    mergeable: Literal["yes", "conflicts", "unknown"] = "unknown"
    ci: CiSummary = field(default_factory=lambda: CiSummary("unknown"))
    issues: list[int] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    file_count: int | None = None
    components: list[str] = field(default_factory=list)
    summary: str = ""
    groups: list[str] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    attention: str = ""


@dataclass
class Issue:
    number: int
    title: str
    author: str
    state: Literal["open", "closed"]
    created_at: str
    updated_at: str
    labels: list[str]
    assignees: list[str]
    body: str
    origin: Origin
    trusted: bool = False
    priority: str = "not set"
    pulls: list[int] = field(default_factory=list)
    groups: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class Branch:
    name: str
    head: str
    last_commit_at: str
    last_author: str
    last_message: str
    compared_with: str
    ahead: int | None
    behind: int | None
    origin: Origin
    pull: int | None = None
    role: Literal["trunk", "promotion", "release", "work", "automated"] = "work"
    state: Literal["permanent", "active", "leftover", "stale", "unlinked"] = "unlinked"
    note: str = ""


@dataclass
class Commit:
    sha: str
    title: str
    author: str
    at: str
    on_release_branch: bool | None
    origin: Origin


@dataclass
class Release:
    tag: str
    name: str
    prerelease: bool
    draft: bool
    published_at: str
    origin: Origin


@dataclass
class Run:
    id: int
    workflow: str
    title: str
    branch: str
    event: str
    commit: str
    state: Literal["passing", "failing", "running", "cancelled", "approval_required", "skipped"]
    started_at: str
    origin: Origin
    pull: int | None = None
    failed_jobs: list[dict[str, str]] = field(default_factory=list)


@dataclass
class Workflow:
    path: str
    name: str
    triggers: list[str]
    jobs: list[str]
    gates: list[str]
    origin: Origin
    registered: bool | None = None
    latest: Run | None = None
    latest_trunk: Run | None = None
    last_success_at: str = ""
    history: list[Run] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class Vulnerability:
    id: str
    aliases: list[str]
    summary: str
    severity: Severity
    cvss: str
    fixed_in: list[str]
    url: str


@dataclass
class Dependency:
    id: str
    name: str
    ecosystem: str
    category: str
    direct: bool
    declared: str
    resolved: str
    parents: list[str]
    usage: str
    usage_source: str
    origin: Origin
    latest: str = ""
    latest_released_at: str = ""
    licence: str = ""
    scan: ScanStatus = "not_scanned"
    scan_detail: str = ""
    vulnerabilities: list[Vulnerability] = field(default_factory=list)
    maintenance: str = "unknown"
    compatibility: str = ""
    update: Literal["current", "outdated", "unsupported", "unknown"] = "unknown"
    shipped: bool = False
    pinned: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass
class RoadmapItem:
    id: str
    title: str
    detail: str
    section: str
    status: str
    # committed: the roadmap says next or in progress. deferred: parked behind a
    # trigger. proposed: speculative. done: said to be done.
    commitment: Literal["committed", "deferred", "proposed", "done"]
    owner: Owner
    trigger: str
    origin: Origin
    # What another source says about the row: that it is done, or done in part.
    checked: str = ""
    overtaken: bool = False


@dataclass
class Step:
    """One step of the order of work that the project keeps in an issue."""

    id: str
    title: str
    kind: str
    pull: int | None
    release: str
    after: list[str]
    todo: str
    done: bool
    waiting_for: list[str]
    not_before: str
    origin: Origin


@dataclass
class Finding:
    id: str
    title: str
    severity: Severity
    area: Literal["security", "supply chain", "maintenance", "quality", "configuration"]
    component: str
    evidence: str
    remediation: str
    owner: Owner
    origin: Origin
    references: list[dict[str, str]] = field(default_factory=list)
    status: Literal["open", "planned", "accepted"] = "open"
    status_note: str = ""


@dataclass
class Task:
    id: str
    title: str
    owner: Owner
    priority: Priority
    priority_reason: str
    status: Literal["backlog", "ready", "in progress", "blocked", "completed"]
    readiness: Literal["actionable", "waiting", "needs clarification"]
    description: str
    reason: str
    acceptance: str
    acceptance_stated: bool
    next_action: str
    origin: Origin
    depends_on: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)


@dataclass
class WorkItem:
    id: str
    title: str
    status: str
    owner: str
    confirmed: bool
    basis: str
    origin: Origin
    pull: int | None = None
    branch: str = ""
    last_activity: str = ""
    ci: str = ""
    prerequisites: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    next_action: str = ""


@dataclass
class HealthCheck:
    id: str
    label: str
    result: Result
    evidence: str
    rule: str
    link: str
    origin: Origin


@dataclass
class Snapshot:
    generated_at: str
    collector_commit: str
    project: dict[str, Any]
    thresholds: dict[str, int]
    sources: list[Source]
    health: list[HealthCheck] = field(default_factory=list)
    pulls: list[Pull] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    branches: list[Branch] = field(default_factory=list)
    commits: list[Commit] = field(default_factory=list)
    contributors: list[dict[str, Any]] = field(default_factory=list)
    releases: list[Release] = field(default_factory=list)
    workflows: list[Workflow] = field(default_factory=list)
    recurring: list[dict[str, Any]] = field(default_factory=list)
    gates: list[dict[str, Any]] = field(default_factory=list)
    dependencies: list[Dependency] = field(default_factory=list)
    overlaps: list[dict[str, Any]] = field(default_factory=list)
    single_points: list[dict[str, str]] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    protections: list[dict[str, str]] = field(default_factory=list)
    roadmap: list[RoadmapItem] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)
    programme: list[dict[str, Any]] = field(default_factory=list)
    risks: list[dict[str, str]] = field(default_factory=list)
    work: list[WorkItem] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)
    working_tree: dict[str, Any] = field(default_factory=dict)
    schema: int = SCHEMA_VERSION
