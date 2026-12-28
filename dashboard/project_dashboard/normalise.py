"""From GitHub's answers to the dashboard's own records. The only module that knows both."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import PurePosixPath
from typing import Any, Literal

import yaml  # type: ignore[import-untyped]

from .collect.documents import TRUSTED, plain
from .collect.git import Checkout
from .collect.github import GitHubData
from .model import (
    Branch,
    Check,
    CiSummary,
    Commit,
    Issue,
    Origin,
    Pull,
    Release,
    Run,
    Workflow,
)
from .settings import Project

Row = dict[str, Any]

CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)", re.I)

# The gates of a delivery pipeline, and the words by which a job or step is known.
GATES: tuple[tuple[str, str], ...] = (
    ("Build", r"\bbuild\b(?!.*docs)"),
    ("Unit tests", r"unit test|receiver tests|python quality & tests"),
    ("Integration tests", r"integration test"),
    ("End-to-end tests", r"end-to-end|\be2e\b|playwright|cypress"),
    ("Static analysis", r"codeql|semgrep|bandit|analy[sz]e|static analysis"),
    ("Linting", r"\blint|hadolint|shellcheck|actionlint|linter"),
    ("Type checking", r"mypy|type analysis|type check"),
    ("Formatting", r"format|shfmt"),
    ("Security scanning", r"gitleaks|trivy|osv|zizmor|scorecard|secret scan|dependency review"),
    ("SBOM generation", r"\bsbom"),
    ("Container scanning", r"scan the image|image.*(trivy|scan)"),
    ("Documentation validation", r"mkdocs|adr validation|lychee|link check|markdown lint"),
    ("Release automation", r"release please|release pr\b|^promote |cut the release"),
    ("Packaging checks", r"hassfest|hacs|add-on linter|add-on image|packag"),
)


def _login(row: Any) -> str:
    return str((row or {}).get("login") or "unknown")


def _check_state(conclusion: str | None, status: str) -> Any:
    if status != "completed":
        return "pending"
    if conclusion == "success":
        return "passing"
    if conclusion in {"skipped", "neutral"}:
        return "skipped"
    if conclusion == "action_required":
        return "approval_required"
    return "failing"


def ci_summary(checks: list[Row] | None, required: set[str], waiting: bool) -> CiSummary:
    """What the checks of one commit add up to. Passing needs every required check to
    have reported; a check that nobody heard of is never counted as passed."""
    if checks is None:
        return CiSummary("unknown")
    latest: dict[str, Row] = {}
    for row in checks:
        name = str(row.get("name"))
        if name not in latest or str(row.get("started_at") or "") >= str(
            latest[name].get("started_at") or ""
        ):
            latest[name] = row
    rows = [
        Check(
            name,
            _check_state(r.get("conclusion"), str(r.get("status"))),
            str(r.get("html_url") or ""),
            name in required,
        )
        for name, r in latest.items()
    ]
    count = Counter(r.state for r in rows)
    done = {r.name for r in rows if r.state in {"passing", "skipped"}}
    summary = CiSummary(
        "none",
        count["passing"] + count["skipped"],
        count["failing"],
        count["pending"],
        sorted(required - done - {r.name for r in rows if r.state in {"failing", "pending"}}),
        [r for r in rows if r.state == "failing"],
    )
    if waiting or count["approval_required"]:
        summary.state = "approval_required"
    elif count["failing"]:
        summary.state = "failing"
    elif count["pending"]:
        summary.state = "pending"
    elif rows:
        summary.state = "incomplete" if summary.missing_required else "passing"
    return summary


def required_checks(data: GitHubData, branch: str) -> set[str]:
    return {
        str(c.get("context"))
        for rule in data.rules.get(branch, [])
        if rule.get("type") == "required_status_checks"
        for c in (rule.get("parameters") or {}).get("required_status_checks") or []
    }


def component(path: str) -> str:
    parts = PurePosixPath(path).parts
    if parts[0] == ".github":
        return "CI and repository"
    if parts[0] == "custom_components":
        return "integration"
    if parts[0] in {"docs", "legal"} or (len(parts) == 1 and path.endswith(".md")):
        return "documentation"
    return parts[0] if len(parts) > 1 else "repository root"


def pulls(data: GitHubData) -> list[Pull]:
    waiting = {
        str(run["head_sha"])
        for rows in data.runs.values()
        for run in rows
        if run.get("conclusion") == "action_required"
    }
    result = []
    for row in data.pulls or []:
        number = int(row["number"])
        merged = bool(row.get("merged_at"))
        state: Literal["open", "merged", "closed"] = (
            "open" if row["state"] == "open" else "merged" if merged else "closed"
        )
        body = str(row.get("body") or "")
        pull = Pull(
            number=number,
            title=str(row["title"]),
            author=_login(row.get("user")),
            source_branch=str(row["head"]["ref"]),
            target_branch=str(row["base"]["ref"]),
            state=state,
            draft=bool(row.get("draft")),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            ended_at=str(row.get("merged_at") or row.get("closed_at") or ""),
            head=str(row["head"]["sha"]),
            labels=[str(label["name"]) for label in row.get("labels") or []],
            issues=sorted({int(n) for n in CLOSES.findall(body)}),
            summary=_summary(body),
            origin=Origin("github.pulls", str(row["html_url"]), str(row["updated_at"])),
        )
        more = data.details.get(number)
        if more:
            _add_details(pull, more, data, waiting)
        result.append(pull)
    return result


def _summary(body: str) -> str:
    """The first paragraph that a person wrote."""
    for part in re.split(r"\n\s*\n", re.sub(r"<!--.*?-->", "", body, flags=re.S)):
        text = plain(part)
        if len(text) > 40 and not text.startswith(("#", "|", "Requested by", ":robot:")):
            return text[:500]
    return ""


def _add_details(pull: Pull, more: Row, data: GitHubData, waiting: set[str]) -> None:
    detail = more.get("detail")
    if detail:
        mergeable = detail.get("mergeable")
        pull.mergeable = "unknown" if mergeable is None else "yes" if mergeable else "conflicts"
        pull.file_count = detail.get("changed_files")
    if more.get("files") is not None:
        pull.files = [str(f["filename"]) for f in more["files"]]
        pull.components = sorted({component(f) for f in pull.files})
    reviews = more.get("reviews")
    if reviews is not None:
        last: dict[str, str] = {}
        for review in reviews:
            if review.get("state") in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
                last[_login(review.get("user"))] = str(review["state"])
        states = set(last.values())
        pull.review = (
            "changes_requested"
            if "CHANGES_REQUESTED" in states
            else "approved"
            if "APPROVED" in states
            else "commented"
            if reviews
            else "none"
        )
    checks = data.checks.get(pull.head)
    pull.ci = ci_summary(
        checks, required_checks(data, pull.target_branch), pull.head in waiting and not checks
    )


def issues(data: GitHubData) -> list[Issue]:
    return [
        Issue(
            number=int(row["number"]),
            title=str(row["title"]),
            author=_login(row.get("user")),
            state="open" if row["state"] == "open" else "closed",
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            labels=[str(label["name"]) for label in row.get("labels") or []],
            assignees=[_login(a) for a in row.get("assignees") or []],
            body=str(row.get("body") or ""),
            trusted=row.get("author_association") in TRUSTED,
            origin=Origin("github.issues", str(row["html_url"]), str(row["updated_at"])),
        )
        for row in data.issues or []
    ]


def branches(data: GitHubData, project: Project) -> list[Branch]:
    result = []
    for row in data.branches or []:
        name = str(row["name"])
        compared = data.compared.get(name) or {}
        commit = _tip(compared, str(row["commit"]["sha"]))
        author = (commit.get("commit") or {}).get("author") or {}
        committer = (commit.get("commit") or {}).get("committer") or {}
        result.append(
            Branch(
                name=name,
                head=str(row["commit"]["sha"]),
                last_commit_at=str(committer.get("date") or author.get("date") or ""),
                last_author=str(author.get("name") or "unknown"),
                last_message=str((commit.get("commit") or {}).get("message") or "").split("\n")[0],
                compared_with=str(compared.get("base") or ""),
                ahead=compared.get("ahead_by"),
                behind=compared.get("behind_by"),
                origin=Origin("github.branches", f"{project.web}/tree/{name}"),
            )
        )
    return result


def _tip(compared: Row, head: str) -> Row:
    """The branch's newest commit, from the comparison that was made anyway."""
    for commit in reversed(compared.get("commits") or []):
        if commit.get("sha") == head:
            return dict(commit)
    if compared.get("status") in {"behind", "identical"}:
        return dict(compared.get("merge_base_commit") or {})
    return {}


def commits(data: GitHubData, project: Project) -> list[Commit]:
    trunk = data.compared.get(project.trunk)
    ahead = None if trunk is None else {str(c.get("sha")) for c in trunk.get("commits") or []}
    return [
        Commit(
            sha=str(row["sha"]),
            title=str(row["commit"]["message"]).split("\n")[0],
            author=str((row.get("author") or {}).get("login") or row["commit"]["author"]["name"]),
            at=str(row["commit"]["committer"]["date"]),
            on_release_branch=None if ahead is None else str(row["sha"]) not in ahead,
            origin=Origin("github.commits", str(row["html_url"])),
        )
        for row in data.commits or []
    ]


def releases(data: GitHubData) -> list[Release]:
    return [
        Release(
            tag=str(row["tag_name"]),
            name=str(row.get("name") or row["tag_name"]),
            prerelease=bool(row.get("prerelease")),
            draft=bool(row.get("draft")),
            published_at=str(row.get("published_at") or ""),
            origin=Origin("github.releases", str(row["html_url"])),
        )
        for row in data.releases or []
    ]


def _run(row: Row, name: str, jobs: list[Row] | None) -> Run:
    conclusion = row.get("conclusion")
    states: dict[str | None, Any] = {
        "success": "passing",
        "cancelled": "cancelled",
        "action_required": "approval_required",
        "skipped": "skipped",
        "neutral": "skipped",
    }
    linked = row.get("pull_requests") or []
    return Run(
        id=int(row["id"]),
        workflow=name,
        title=str(row.get("display_title") or ""),
        branch=str(row.get("head_branch") or ""),
        event=str(row.get("event") or ""),
        commit=str(row.get("head_sha") or ""),
        state="running" if row.get("status") != "completed" else states.get(conclusion, "failing"),
        started_at=str(row["created_at"]),
        origin=Origin("github.actions", str(row["html_url"]), str(row.get("updated_at") or "")),
        pull=int(linked[0]["number"]) if linked else None,
        failed_jobs=[
            {
                "job": str(job["name"]),
                "step": "; ".join(
                    str(s["name"])
                    for s in job.get("steps") or []
                    if s.get("conclusion") == "failure"
                )
                or "no step named",
                "url": str(job.get("html_url") or ""),
            }
            for job in jobs or []
            if job.get("conclusion") in {"failure", "timed_out"}
        ],
    )


def workflows(data: GitHubData, checkout: Checkout, project: Project) -> list[Workflow]:
    """Each workflow file of the clone, joined with what GitHub knows of its runs."""
    known = {str(w["path"]): w for w in data.workflows or []}
    result = []
    paths = [f for f in checkout.files if re.fullmatch(r"\.github/workflows/[\w.-]+\.ya?ml", f)]
    for path in paths:
        text = checkout.text(path) or ""
        name, triggers, jobs, steps = _read_workflow(text, path)
        gates = [
            g
            for g, words in GATES
            if re.search(words, "\n".join([name, *jobs, *steps]), re.I | re.M)
        ]
        workflow = Workflow(
            path=path,
            name=name,
            triggers=triggers,
            jobs=jobs,
            gates=gates,
            origin=Origin("github.actions", project.file_url(path)),
            registered=None if data.workflows is None else path in known,
        )
        rows = data.runs.get(path, [])
        workflow.history = [_run(r, name, data.jobs.get(int(r["id"]))) for r in rows]
        done = [r for r in workflow.history if r.state in {"passing", "failing"}]
        workflow.latest = next(iter(workflow.history), None)
        workflow.latest_trunk = next(
            (r for r in done if r.branch in project.promotion and r.event != "pull_request"), None
        )
        workflow.last_success_at = next((r.started_at for r in done if r.state == "passing"), "")
        workflow.counts = dict(Counter(r.state for r in workflow.history))
        result.append(workflow)
    return result


def _read_workflow(text: str, path: str) -> tuple[str, list[str], list[str], list[str]]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        data = None
    if not isinstance(data, dict):
        return path, [], [], []
    # YAML 1.1 reads the key `on` as true.
    on = data.get("on", data.get(True)) or {}
    triggers = [on] if isinstance(on, str) else [str(t) for t in on]
    jobs, steps = [], []
    for key, job in (data.get("jobs") or {}).items():
        if isinstance(job, dict):
            jobs.append(str(job.get("name") or key))
            steps += [str(s.get("name") or s.get("uses") or "") for s in job.get("steps") or []]
    return str(data.get("name") or path), triggers, jobs, steps
