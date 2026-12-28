"""What GitHub says about the repository, as GitHub says it."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .. import clock
from ..settings import Project
from .http import Fetcher, SourceError
from .journal import Journal

Row = dict[str, Any]

RUNS_PER_WORKFLOW = 100
FAILED_RUNS_READ = 40
# Asks for alerts about leaked secrets without the secrets.
HIDE = "hide_secret=true"


@dataclass
class GitHubData:
    repository: Row | None = None
    pulls: list[Row] | None = None
    details: dict[int, Row] = field(default_factory=dict)
    issues: list[Row] | None = None
    replies: list[Row] | None = None
    branches: list[Row] | None = None
    compared: dict[str, Row] = field(default_factory=dict)
    commits: list[Row] | None = None
    contributors: list[Row] | None = None
    releases: list[Row] | None = None
    workflows: list[Row] | None = None
    runs: dict[str, list[Row]] = field(default_factory=dict)
    jobs: dict[int, list[Row]] = field(default_factory=dict)
    checks: dict[str, list[Row]] = field(default_factory=dict)
    rules: dict[str, list[Row]] = field(default_factory=dict)
    rulesets: list[Row] | None = None
    dependabot: list[Row] | None = None
    code_scanning: list[Row] | None = None
    secret_scanning: list[Row] | None = None


# What a row has to have to be of use. The rest is optional everywhere above.
NEEDED: dict[str, tuple[str, ...]] = {
    "pulls": (
        "number", "title", "state", "created_at", "updated_at", "html_url",
        "head.sha", "head.ref", "base.ref",
    ),
    "issues": ("number", "title", "state", "created_at", "updated_at", "html_url"),
    "branches": ("name", "commit.sha"),
    "commits": (
        "sha", "html_url", "commit.message", "commit.author.name", "commit.committer.date",
    ),
    "releases": ("tag_name", "html_url"),
    "workflows": ("id", "path"),
    "rulesets": ("id", "name"),
    "runs": ("id", "created_at", "html_url", "head_sha", "status"),
}  # fmt: skip


def _has(row: Any, path: str) -> bool:
    for key in path.split("."):
        if not isinstance(row, dict) or row.get(key) is None:
            return False
        row = row[key]
    return True


def usable(kind: str, rows: list[Any] | None, journal: Journal, source: str) -> Any:
    """The rows that can be used. The others are counted in the source's own record."""
    if rows is None:
        return None
    good = [r for r in rows if all(_has(r, path) for path in NEEDED[kind])]
    if len(good) < len(rows):
        journal.partly(source, f"{len(rows) - len(good)} of {len(rows)} records are incomplete.")
    return good


async def _quiet(asking: Any, kind: type = dict) -> Any | None:
    """A detail that may be missing, or of another shape, without the source being so."""
    try:
        data = (await asking).data
    except SourceError:
        return None
    if not isinstance(data, kind):
        return None
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else data


async def collect(fetch: Fetcher, project: Project, journal: Journal) -> GitHubData:
    repo = f"repos/{project.repository}"
    web = project.web
    data = GitHubData()
    since = clock.stamp(clock.now() - timedelta(days=90))

    (
        data.repository,
        data.pulls,
        issues,
        data.branches,
        data.commits,
        data.contributors,
        data.releases,
        workflows,
        rulesets,
        data.dependabot,
        data.code_scanning,
        data.secret_scanning,
    ) = await asyncio.gather(
        journal.read("github.repository", "Repository settings", fetch.github(repo), web, dict),
        journal.read(
            "github.pulls",
            "Pull requests",
            fetch.github_pages(f"{repo}/pulls", state="all", sort="updated", direction="desc"),
            f"{web}/pulls",
        ),
        journal.read(
            "github.issues",
            "Issues",
            fetch.github_pages(f"{repo}/issues", state="all"),
            f"{web}/issues",
        ),
        journal.read(
            "github.branches", "Branches", fetch.github_pages(f"{repo}/branches"), f"{web}/branches"
        ),
        journal.read(
            "github.commits",
            f"Commits on {project.trunk}",
            fetch.github_pages(f"{repo}/commits", sha=project.trunk, since=since, limit=300),
            f"{web}/commits/{project.trunk}",
        ),
        journal.read(
            "github.contributors",
            "Contributors",
            fetch.github_pages(f"{repo}/contributors"),
            f"{web}/graphs/contributors",
        ),
        journal.read(
            "github.releases", "Releases", fetch.github_pages(f"{repo}/releases"), f"{web}/releases"
        ),
        journal.read(
            "github.actions",
            "Workflows and their runs",
            fetch.github_pages(f"{repo}/actions/workflows", key="workflows"),
            f"{web}/actions",
        ),
        journal.read(
            "github.rulesets",
            "Branch and tag rulesets",
            fetch.github_pages(f"{repo}/rulesets"),
            f"{web}/rules",
        ),
        journal.read(
            "github.dependabot",
            "Dependabot alerts",
            fetch.github_pages(f"{repo}/dependabot/alerts", state="open"),
            f"{web}/security/dependabot",
        ),
        journal.read(
            "github.code_scanning",
            "Code scanning alerts",
            fetch.github_pages(f"{repo}/code-scanning/alerts", state="open"),
            f"{web}/security/code-scanning",
        ),
        journal.read(
            "github.secret_scanning",
            "Secret scanning alerts",
            fetch.github_pages(f"{repo}/secret-scanning/alerts?{HIDE}", state="open"),
            f"{web}/security/secret-scanning",
        ),
    )
    # GitHub lists pull requests as issues too.
    issues = usable("issues", issues, journal, "github.issues")
    data.issues = None if issues is None else [i for i in issues if "pull_request" not in i]
    data.pulls = usable("pulls", data.pulls, journal, "github.pulls")
    data.branches = usable("branches", data.branches, journal, "github.branches")
    data.commits = usable("commits", data.commits, journal, "github.commits")
    data.releases = usable("releases", data.releases, journal, "github.releases")
    rulesets = usable("rulesets", rulesets, journal, "github.rulesets")
    data.workflows = usable("workflows", workflows, journal, "github.actions")

    await asyncio.gather(
        _pull_details(fetch, repo, data),
        _branch_details(fetch, repo, project, data),
        _workflow_runs(fetch, repo, journal, data),
        _ruleset_details(fetch, repo, rulesets, data),
        _order_replies(fetch, repo, project, journal, data),
    )
    return data


async def _pull_details(fetch: Fetcher, repo: str, data: GitHubData) -> None:
    async def one(pull: Row) -> None:
        number, head = pull["number"], pull["head"]["sha"]
        detail, reviews, files, checks = await asyncio.gather(
            _quiet(fetch.github(f"{repo}/pulls/{number}")),
            _quiet(fetch.github_pages(f"{repo}/pulls/{number}/reviews"), list),
            _quiet(fetch.github_pages(f"{repo}/pulls/{number}/files", limit=300), list),
            _quiet(fetch.github_pages(f"{repo}/commits/{head}/check-runs", key="check_runs"), list),
        )
        data.details[number] = {"detail": detail, "reviews": reviews, "files": files}
        if checks is not None:
            data.checks[head] = checks

    await asyncio.gather(*(one(p) for p in data.pulls or [] if p["state"] == "open"))


async def _branch_details(fetch: Fetcher, repo: str, project: Project, data: GitHubData) -> None:
    async def compare(name: str) -> None:
        base = project.release_branch if name == project.trunk else project.trunk
        found = await _quiet(fetch.github(f"{repo}/compare/{base}...{name}"))
        if found is not None:
            data.compared[name] = {**found, "base": base}

    async def permanent(name: str) -> None:
        rules = await _quiet(fetch.github_pages(f"{repo}/rules/branches/{name}"), list)
        if rules is not None:
            data.rules[name] = rules
        head = next((b["commit"]["sha"] for b in data.branches or [] if b["name"] == name), "")
        if head and head not in data.checks:
            checks = await _quiet(
                fetch.github_pages(f"{repo}/commits/{head}/check-runs", key="check_runs"),
                list,
            )
            if checks is not None:
                data.checks[head] = checks

    await asyncio.gather(*(compare(b["name"]) for b in data.branches or []))
    await asyncio.gather(*(permanent(name) for name in project.promotion))


async def _workflow_runs(fetch: Fetcher, repo: str, journal: Journal, data: GitHubData) -> None:
    async def runs(workflow: Row) -> None:
        found = await _quiet(
            fetch.github_pages(
                f"{repo}/actions/workflows/{workflow['id']}/runs",
                key="workflow_runs",
                limit=RUNS_PER_WORKFLOW,
            ),
            list,
        )
        if found is not None:
            data.runs[workflow["path"]] = usable("runs", found, journal, "github.actions")

    async def jobs(run: Row) -> None:
        found = await _quiet(
            fetch.github_pages(f"{repo}/actions/runs/{run['id']}/jobs", key="jobs"),
            list,
        )
        if found is not None:
            data.jobs[run["id"]] = found

    await asyncio.gather(*(runs(w) for w in data.workflows or []))
    failed = [r for rows in data.runs.values() for r in rows if r.get("conclusion") == "failure"]
    failed.sort(key=lambda r: r["created_at"], reverse=True)
    await asyncio.gather(*(jobs(r) for r in failed[:FAILED_RUNS_READ]))


async def _ruleset_details(
    fetch: Fetcher, repo: str, rulesets: list[Row] | None, data: GitHubData
) -> None:
    if rulesets is None:
        return
    found = await asyncio.gather(
        *(_quiet(fetch.github(f"{repo}/rulesets/{r['id']}")) for r in rulesets)
    )
    data.rulesets = [detail or listed for detail, listed in zip(found, rulesets, strict=True)]


async def _order_replies(
    fetch: Fetcher, repo: str, project: Project, journal: Journal, data: GitHubData
) -> None:
    if project.order_issue:
        data.replies = await journal.read(
            "github.order",
            f"Answers under the order of work, issue #{project.order_issue}",
            fetch.github_pages(f"{repo}/issues/{project.order_issue}/comments"),
            f"{project.web}/issues/{project.order_issue}",
        )
