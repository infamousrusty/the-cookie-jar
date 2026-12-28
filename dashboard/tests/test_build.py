"""A whole collection, over this clone, with a network that works, fails or lies."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fakes import REPO, Network, check, clone, issue, ok, project, pull

from project_dashboard import build
from project_dashboard.collect import http
from project_dashboard.collect.git import Checkout
from project_dashboard.collect.http import RawReply
from project_dashboard.model import Snapshot
from project_dashboard.settings import Settings

API = "api.github.com/repos/infamousrusty/the-cookie-jar"


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """No waiting between attempts, and no credential from whoever runs the tests."""

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setitem(http.Fetcher.__init__.__kwdefaults__, "sleep", no_sleep)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("DASHBOARD_GITHUB_TOKEN", raising=False)


def collected(network: Network, folder: Path, root: Path = REPO) -> Snapshot:
    settings = Settings(folder / "state")
    return asyncio.run(build.collect_with(network, root, project(), settings))


def working() -> Network:
    head = f"{1:040d}"
    commit = {"author": {"name": "a", "date": "2026-12-27T00:00:00Z"}, "message": "feat: x",
              "committer": {"date": "2026-12-27T00:00:00Z"}}  # fmt: skip
    tip = {"sha": "d" * 40, "commit": commit, "html_url": "https://github.com/c", "author": None}
    return Network(
        {
            API: {"description": "d", "visibility": "private", "license": None,
                  "security_and_analysis": {"secret_scanning": {"status": "enabled"}}},
            f"{API}/pulls": [pull(1)],
            f"{API}/pulls/1": {"mergeable": True, "changed_files": 1},
            f"{API}/pulls/1/reviews": [],
            f"{API}/pulls/1/files": [{"filename": "bridge/a.py"}],
            f"{API}/commits/{head}/check-runs": {"check_runs": [check("Unit")]},
            f"{API}/issues": [issue(3), {**issue(1), "pull_request": {}}],
            f"{API}/branches": [{"name": "dev", "commit": {"sha": "d" * 40}}],
            f"{API}/compare/main...dev": {"ahead_by": 1, "behind_by": 0, "status": "ahead",
                                          "commits": [tip]},
            f"{API}/commits": [tip],
            f"{API}/contributors": [{"login": "a", "contributions": 2, "type": "User"}],
            f"{API}/releases": [],
            f"{API}/actions/workflows": {"workflows": []},
            f"{API}/rulesets": [],
            f"{API}/dependabot/alerts": [],
        }
    )  # fmt: skip


def test_with_answers_the_records_are_joined(tmp_path: Path) -> None:
    snapshot = collected(working(), tmp_path)
    assert [p.number for p in snapshot.pulls] == [1]
    assert snapshot.pulls[0].components == ["bridge"]
    assert [i.number for i in snapshot.issues] == [3], "a pull request is not an issue"
    assert snapshot.commits[0].on_release_branch is False
    assert snapshot.branches[0].role == "trunk"
    states = {s.id: s.status for s in snapshot.sources}
    assert states["github.pulls"] == "ok" and states["github.code_scanning"] == "unavailable"


def test_secrets_are_asked_for_without_the_secret(tmp_path: Path) -> None:
    network = working()
    collected(network, tmp_path)
    asked = [url for _, url, _, _ in network.asked if "/secret-scanning/" in url]
    assert len(asked) == 1 and "hide_secret=true" in asked[0] and "state=open" in asked[0]


def test_every_record_names_a_source_that_is_listed(tmp_path: Path) -> None:
    data = json.loads(build.encode(collected(working(), tmp_path)))
    listed = {s["id"] for s in data["sources"]}
    seen = 0
    for name, rows in data.items():
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and "origin" in row:
                    seen += 1
                    assert row["origin"]["source"] in listed, f"{name}: {row['origin']}"
    assert seen > 50


@pytest.mark.parametrize(
    "failure",
    [
        OSError("no route"),
        RawReply(401, {}, b"{}"),
        RawReply(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9999999999"}, b""),
        RawReply(500, {}, b"oops"),
        RawReply(200, {}, b"<html>"),
        ok({"unexpected": True}),
        ok([]),
        ok(None),
        ok(["x"]),
        ok([{"number": 1}]),
    ],
)
def test_without_answers_the_local_half_stands_and_nothing_is_claimed(
    failure: Any, tmp_path: Path
) -> None:
    snapshot = collected(Network(otherwise=failure), tmp_path)
    assert len(snapshot.dependencies) > 40 and len(snapshot.roadmap) > 20
    assert snapshot.pulls == [] and snapshot.tasks
    shipped = [d for d in snapshot.dependencies if d.shipped and d.resolved]
    assert shipped and all(d.scan in {"unavailable", "not_scanned"} for d in shipped)
    results = {c.id: c.result for c in snapshot.health}
    assert results["ci-dev"] == "unknown" and results["shipped-vulnerabilities"] == "unknown"
    assert results["secret-scanning"] == "unknown"


def test_a_broken_record_costs_itself_only_and_is_counted(tmp_path: Path) -> None:
    network = working()
    network.table[f"{API}/pulls"] = [pull(1), pull(2, head=None), {"number": 3}]
    snapshot = collected(network, tmp_path)
    assert [p.number for p in snapshot.pulls] == [1]
    source = next(s for s in snapshot.sources if s.id == "github.pulls")
    assert source.status == "partial" and "2 of 3" in source.detail


def test_a_clone_that_is_behind_is_told(tmp_path: Path) -> None:
    (tmp_path / "r").mkdir()
    root = clone(tmp_path / "r", {"README.md": "x"})
    network = working()

    def status() -> str:
        snapshot = collected(network, tmp_path, root)
        return next(s for s in snapshot.sources if s.id == "git.files").status

    assert status() == "partial"
    head = Checkout(root).git("rev-parse", "HEAD")
    network.table[f"{API}/branches"] = [{"name": "dev", "commit": {"sha": head}}]
    assert status() == "ok"


def test_an_outage_keeps_the_last_answers_and_says_so(tmp_path: Path) -> None:
    collected(working(), tmp_path)
    snapshot = collected(Network(otherwise=OSError("down")), tmp_path)
    source = next(s for s in snapshot.sources if s.id == "github.pulls")
    assert (source.status, source.freshness) == ("partial", "cached")
    assert [p.number for p in snapshot.pulls] == [1]


def test_an_empty_clone_is_no_error(tmp_path: Path) -> None:
    (tmp_path / "r").mkdir()
    root = clone(tmp_path / "r", {"README.md": "x"})
    snapshot = collected(working(), tmp_path, root)
    assert snapshot.roadmap == [] and snapshot.workflows == []
    states = {s.id: s.status for s in snapshot.sources}
    assert states["docs.roadmap"] == "unavailable"


def test_the_kept_snapshot_is_private_and_holds_no_issue_text(tmp_path: Path) -> None:
    network = working()
    network.table[f"{API}/issues"] = [issue(3, body="a private paragraph")]
    snapshot = collected(network, tmp_path)
    build.save(snapshot, tmp_path / "state")
    file = tmp_path / "state" / "snapshot.json"
    assert file.stat().st_mode & 0o777 == 0o600
    assert "a private paragraph" not in file.read_text()
    assert build.load(tmp_path / "state") == file.read_bytes()
    file.write_text('{"schema": 99}')
    assert build.load(tmp_path / "state") is None
