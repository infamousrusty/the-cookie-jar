"""What is concluded about pull requests, issues, branches, runs, findings and tasks."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from fakes import check, issue, project, pull

from project_dashboard import normalise
from project_dashboard.collect import documents
from project_dashboard.collect.github import GitHubData
from project_dashboard.collect.journal import Journal
from project_dashboard.model import (
    CiSummary,
    Finding,
    Origin,
    Pull,
    RoadmapItem,
    Run,
    Step,
    Workflow,
)
from project_dashboard.rules import findings, health, records, tasks

MOMENT = datetime(2026, 12, 28, 0, 30, tzinfo=UTC)
RULES = {
    "dev": [
        {
            "type": "required_status_checks",
            "parameters": {"required_status_checks": [{"context": "Unit"}, {"context": "Lint"}]},
        }
    ]
}


def classified(row: dict[str, Any], checks: list[dict[str, Any]] | None, **more: Any) -> Pull:
    data = GitHubData(pulls=[row], rules=RULES)
    data.details[row["number"]] = {
        "detail": {"mergeable": more.get("mergeable", True), "changed_files": 1},
        "reviews": more.get("reviews", []),
        "files": [{"filename": "bridge/x.py"}],
    }
    if checks is not None:
        data.checks[row["head"]["sha"]] = checks
    if more.get("waiting"):
        run = {"head_sha": row["head"]["sha"], "conclusion": "action_required"}
        data.runs["ci.yml"] = [run]
    found = normalise.pulls(data)
    records.classify_pulls(found, more.get("steps", []), project(), MOMENT)
    return found[0]


GREEN = [check("Unit"), check("Lint")]


def step(name: str, **changes: Any) -> Step:
    values: dict[str, Any] = {
        "id": name, "title": f"Title of {name}", "kind": "merge", "pull": None,
        "release": "alpha.10", "after": [], "todo": "", "done": False, "waiting_for": [],
        "not_before": "", "origin": Origin("github.issues"),
    }  # fmt: skip
    return Step(**{**values, **changes})


# --- Checks ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("checks", "state"),
    [
        (GREEN, "passing"),
        ([check("Unit"), check("Lint", "skipped")], "passing"),
        ([check("Unit"), check("Lint", "failure")], "failing"),
        ([check("Unit"), check("Lint", "timed_out")], "failing"),
        ([check("Unit"), check("Lint", "startup_failure")], "failing"),
        ([check("Unit"), check("Lint", None)], "pending"),
        ([check("Unit")], "incomplete"),
        ([check("Unit"), check("Lint", "action_required")], "approval_required"),
        ([], "none"),
        (None, "unknown"),
    ],
)
def test_only_what_every_required_check_reported_is_passing(checks: Any, state: str) -> None:
    assert normalise.ci_summary(checks, {"Unit", "Lint"}, False).state == state


def test_the_newest_run_of_a_check_counts() -> None:
    again = [
        check("Unit", "failure", started_at="2026-12-27T10:00:00Z"),
        check("Unit", started_at="2026-12-27T11:00:00Z"),
    ]
    assert normalise.ci_summary(again, {"Unit"}, False).state == "passing"
    assert normalise.ci_summary(again[::-1], {"Unit"}, False).state == "passing"


# --- Pull requests --------------------------------------------------------------------


def test_a_ready_and_green_pull_request_waits_for_the_owner() -> None:
    found = classified(pull(1), GREEN)
    assert {"ready for review", "awaiting human review"} <= set(found.groups)
    assert found.attention == "It waits for you"


def test_a_failing_one_waits_for_claude_and_names_the_check() -> None:
    found = classified(pull(1), [check("Unit"), check("Lint", "failure")])
    assert {"CI failing", "awaiting Claude"} <= set(found.groups)
    assert "awaiting human review" not in found.groups
    assert "Lint" in found.actions[0]


def test_conflicts_and_requested_changes_are_told() -> None:
    found = classified(pull(1), GREEN, mergeable=False)
    assert "merge conflicts" in found.groups and "ready for review" not in found.groups
    asked = [{"user": {"login": "x"}, "state": "CHANGES_REQUESTED"}]
    assert "changes requested" in classified(pull(1), GREEN, reviews=asked).groups
    settled = [*asked, {"user": {"login": "x"}, "state": "APPROVED"}]
    assert classified(pull(1), GREEN, reviews=settled).review == "approved"


def test_checks_that_nobody_allowed_to_run_are_not_passed() -> None:
    row = pull(1, head={"ref": "release-please--branches--dev", "sha": "1" * 40})
    found = classified(row, [], waiting=True)
    assert found.ci.state == "approval_required"
    assert {"CI awaiting approval", "awaiting human review"} <= set(found.groups)


def test_a_draft_that_waits_for_another_step_is_nobodys_move() -> None:
    steps = [step("first"), step("second", pull=1, waiting_for=["first"])]
    found = classified(pull(1, draft=True), GREEN, steps=steps)
    assert "draft" in found.groups
    assert not {"awaiting Claude", "awaiting human review"} & set(found.groups)
    assert "Title of first" in found.actions[0]


def test_an_appointed_time_is_named() -> None:
    steps = [step("release", pull=1, not_before="2026-12-28T14:33:00Z")]
    assert classified(pull(1), GREEN, steps=steps).attention.endswith("28 December, 14:33 UTC")


def test_old_merged_and_closed_ones_have_their_groups() -> None:
    assert "stale" in classified(pull(1, updated_at="2026-12-01T00:00:00Z"), GREEN).groups
    merged = pull(2, state="closed", merged_at="2026-12-27T00:00:00Z")
    assert classified(merged, None).groups == ["merged", "recently merged"]
    assert classified(pull(3, state="closed"), None).groups == ["closed without merging"]


# --- Issues and branches --------------------------------------------------------------


def test_issues_are_grouped_and_what_they_lack_is_said() -> None:
    data = GitHubData(
        issues=[
            issue(1, title="The map does not load tiles", labels=[{"name": "bug"}]),
            issue(2, title="Map does not load the tiles", updated_at="2026-11-01T00:00:00Z"),
            issue(89, title="Order"),
        ],
        pulls=[pull(5, body="Fixes #1")],
    )
    found = normalise.issues(data)
    records.classify_issues(found, normalise.pulls(data), project(), MOMENT)
    first, second, tracker = found
    assert {"open", "bug", "in progress"} <= set(first.groups) and first.pulls == [5]
    assert {"No owner.", "No acceptance criteria."} <= set(first.notes)
    assert any(n.startswith("Possible duplicate of #2") for n in first.notes)
    assert any(n.startswith("Potentially stale") for n in second.notes)
    assert "tracker" in tracker.groups and "No owner." not in tracker.notes


def test_a_branch_is_active_only_with_a_reason() -> None:
    def row(name: str) -> dict[str, Any]:
        return {"name": name, "commit": {"sha": name}}

    def tip(name: str, at: str) -> dict[str, Any]:
        commit = {"message": "m", "author": {"name": "n", "date": at}, "committer": {"date": at}}
        return {
            "base": "dev", "ahead_by": 1, "behind_by": 0, "status": "ahead",
            "commits": [{"sha": name, "commit": commit}],
        }  # fmt: skip

    data = GitHubData(
        branches=[row(n) for n in ("dev", "claude/topic-1", "gone", "old", "new")],
        compared={
            "claude/topic-1": tip("claude/topic-1", "2026-12-27T00:00:00Z"),
            "gone": tip("gone", "2026-12-27T00:00:00Z"),
            "old": tip("old", "2026-11-01T00:00:00Z"),
            "new": tip("new", "2026-12-27T00:00:00Z"),
        },
        pulls=[pull(1), pull(2, state="closed", head={"ref": "gone", "sha": "g"})],
    )
    found = normalise.branches(data, project())
    records.classify_branches(found, normalise.pulls(data), project(), MOMENT)
    states = {b.name: b.state for b in found}
    assert states == {
        "dev": "permanent",
        "claude/topic-1": "active",
        "gone": "leftover",
        "old": "stale",
        "new": "unlinked",
    }


# --- Runs -----------------------------------------------------------------------------


def workflow(states: list[str], step_name: str = "Test") -> Workflow:
    flow = Workflow("w.yml", "Promote", ["push"], ["job"], [], Origin("github.actions"))
    flow.registered = True
    for hour, state in enumerate(states):
        jobs = [{"job": "job", "step": step_name, "url": ""}] if state == "failing" else []
        at = f"2026-12-27T{20 - hour:02d}:00:00Z"
        run: Any = state
        flow.history.append(
            Run(hour, "Promote", "t", "dev", "push", "c", run, at, Origin("x"), None, jobs)
        )
    return flow


def test_a_failure_recurs_from_the_third_time_and_a_pass_ends_it() -> None:
    assert records.recurring_failures([workflow(["failing"] * 2)], project()) == []
    still = records.recurring_failures([workflow(["failing"] * 3)], project())
    assert (still[0]["count"], still[0]["passed_since"], still[0]["by_design"]) == (3, False, "")
    over = records.recurring_failures([workflow(["passing", *["failing"] * 3])], project())
    assert over[0]["passed_since"] is True


def test_a_stop_by_design_is_not_a_failure_to_repair() -> None:
    flow = workflow(["failing"] * 4, "Require Code Owner approval for the current staging commit")
    found = records.recurring_failures([flow], project())
    assert found[0]["by_design"]
    checks = health.checks(
        CiSummary("passing"), CiSummary("passing"), [], [], [flow], found, [], project(), Journal()
    )
    assert next(c for c in checks if c.id == "recurring").result != "fail"


# --- The order of work ----------------------------------------------------------------


def order_issue(steps: Any, **changes: Any) -> dict[str, Any]:
    text = steps if isinstance(steps, str) else json.dumps({"steps": steps})
    return issue(89, body=f"<!-- cookiejar-order:v1 -->\n```json\n{text}\n```\n", **changes)


def test_the_order_is_read_from_the_owners_side_only() -> None:
    good = order_issue([{"id": "a", "title": "A"}])
    assert documents.order([good], 89)[0][0]["id"] == "a"
    for bad in (
        [order_issue([{"id": "a", "title": "A"}], author_association="NONE")],
        [order_issue("{")],
        [issue(89)],
        [],
    ):
        steps, why = documents.order(bad, 89)
        assert steps == [] and why


def test_answers_of_strangers_do_not_count() -> None:
    def comment(who: str, signal: str) -> dict[str, Any]:
        reply = json.dumps({"step": "a", "from": "me", "signal": signal})
        return {"author_association": who, "body": f"x <!-- cookiejar-reply:v1 {reply} -->",
                "created_at": "2026-12-27T00:00:00Z", "html_url": ""}  # fmt: skip

    said = [comment("OWNER", "look"), comment("NONE", "done")]
    assert documents.replies(said)["a"]["signal"] == "look"


def test_steps_wait_for_what_is_not_done() -> None:
    raw = [
        {"id": "a", "title": "A", "pr": 1},
        {"id": "b", "title": "B", "after": ["a", "long gone"]},
        {"id": "c", "title": "C", "after": ["b"]},
    ]
    before = documents.steps(raw, {}, set(), "", "2026-12-27T00:00:00Z")
    assert [s.waiting_for for s in before] == [[], ["a"], ["b"]]
    after = documents.steps(raw, {"b": {"signal": "done"}}, {1}, "", "2026-12-27T00:00:00Z")
    assert [s.done for s in after] == [True, True, False] and after[2].waiting_for == []


@pytest.mark.parametrize(
    ("todo", "at"),
    [
        ("Not before 28 December, 14:33 UTC. Then", "2026-12-28T14:33:00Z"),
        ("Not before 3 January", "2027-01-03T00:00:00Z"),
        ("Not before 31 February", ""),
        ("Not before alpha.10 has reached main", ""),
        ("Whenever", ""),
    ],
)
def test_an_appointed_time_is_read(todo: str, at: str) -> None:
    assert documents.not_before(todo, "2026-12-27T00:00:00Z") == at


# --- Tasks ----------------------------------------------------------------------------


def build(**changes: Any) -> list[Any]:
    values: dict[str, Any] = {
        "steps": [], "answers": {}, "pulls": [], "issues": [], "roadmap": [], "findings": [],
        "hardware": [], "next_release": "", "released": set(), "project": project(),
        "moment": MOMENT,
    }  # fmt: skip
    return tasks.build(**{**values, **changes})


def test_merging_is_the_owners_and_writing_is_claudes() -> None:
    made = {
        t.id: t
        for t in build(
            steps=[
                step("merge", pull=1, todo="Press Squash and merge."),
                step("open", title="Merge the docs (number follows)", after=["merge"],
                     waiting_for=["merge"], todo="Nothing yet. It is written."),
                step("early", not_before="2026-12-28T14:33:00Z"),
            ]
        )
    }  # fmt: skip
    assert (made["ORDER-merge"].owner, made["ORDER-merge"].status) == ("me", "ready")
    assert made["ORDER-open"].owner == "claude"
    assert made["ORDER-open"].title == "Open the pull request for the docs"
    assert made["ORDER-open"].status == "blocked"
    assert made["ORDER-open"].depends_on == ["ORDER-merge"]
    assert made["ORDER-early"].readiness == "waiting"


def test_a_question_of_the_owner_is_a_task_until_it_is_answered() -> None:
    asked = {"signal": "look", "from": "me", "at": "", "url": ""}
    assert build(answers={"a": asked})[0].id == "ASK-a"
    assert build(answers={"a": {**asked, "from": "chat", "signal": ""}}) == []


def test_a_strangers_issue_is_for_the_owner_to_judge() -> None:
    data = GitHubData(issues=[issue(7, author_association="NONE"), issue(8)])
    found = normalise.issues(data)
    records.classify_issues(found, [], project(), MOMENT)
    owners = {t.id: (t.owner, t.readiness) for t in build(issues=found)}
    assert owners["ISSUE-7"] == ("me", "needs clarification")
    assert owners["ISSUE-8"][0] == "claude"


def row(name: str, status: str, commitment: Any, owner: Any = "claude", **more: Any) -> RoadmapItem:
    return RoadmapItem(name, name, name, "Next", status, commitment, owner, "", Origin("x"), **more)


def test_the_roadmap_gives_tasks_only_for_what_is_agreed_and_open() -> None:
    made = {
        t.id: t
        for t in build(
            roadmap=[
                row("A", "next", "committed"),
                row("B", "speculative", "proposed"),
                row("C", "done", "done"),
                row("D", "deferred", "deferred"),
                row("E", "open decision", "committed", "me"),
                row("F", "next", "committed", overtaken=True, checked="It is published."),
            ]
        )
    }
    assert set(made) == {"A", "D", "E"}
    assert (made["D"].status, made["E"].owner) == ("blocked", "me")
    assert not any(t.status == "completed" for t in made.values())


def test_the_device_list_waits_for_the_release_and_ends_with_the_record() -> None:
    record = [{"Release": "1.0.0-alpha.8", "5 Stop": "not tested"}]
    waits = build(hardware=record, next_release="1.0.0-alpha.10")[0]
    assert (waits.owner, waits.status) == ("me", "blocked")
    ready = build(hardware=record, next_release="1.0.0-alpha.10", released={"v1.0.0-alpha.10"})[0]
    assert ready.status == "ready"
    on_record = [*record, {"Release": "1.0.0-alpha.10"}]
    assert build(hardware=on_record, next_release="1.0.0-alpha.10") == []


def test_a_correction_of_the_project_file_is_applied_and_told() -> None:
    made = build(roadmap=[row("ROAD-92ba10", "deferred", "deferred")])[0]
    assert made.owner == "me" and "project.toml" in made.priority_reason


# --- Findings and health --------------------------------------------------------------


def finding(name: str, component: str = "a/b.txt") -> Finding:
    return Finding(name, "t", "medium", "security", component, "e", "r", "claude", Origin("x"))


def test_a_pull_request_that_touches_the_file_is_named_and_not_believed() -> None:
    one = finding("FIND-x")
    data = GitHubData(pulls=[pull(4)])
    data.details[4] = {"detail": {}, "reviews": [], "files": [{"filename": "a/b.txt"}]}
    findings._open_changes(one, normalise.pulls(data))
    assert "#4" in one.status_note and one.status == "open"
    made = build(findings=[one])[0]
    assert made.status == "ready" and "First see whether #4" in made.next_action


def test_a_finding_that_the_roadmap_plans_is_not_a_second_task() -> None:
    one = finding("FIND-outdated-bleak")
    planned = row("ROAD-1", "deferred", "deferred")
    planned.title = "Bluetooth library to bleak 3.x"
    findings._planned(one, [planned])
    assert one.status == "planned" and "ROAD-1" in one.status_note
    assert build(findings=[one]) == []


def ruleset(name: str, contexts: list[str], **more: Any) -> dict[str, Any]:
    return {
        "name": name, "enforcement": "active", "bypass_actors": [],
        "rules": [{"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": c} for c in contexts]}}], **more,
    }  # fmt: skip


def test_the_roadmap_is_compared_with_the_rulesets() -> None:
    both = ["Add-on image (amd64)", "Add-on image (aarch64)"]
    deletion = {
        "name": "restrict-deletion", "enforcement": "active", "bypass_actors": [],
        "rules": [{"type": "deletion"}],
        "conditions": {"ref_name": {"include": [
            "refs/heads/dev", "refs/heads/staging", "refs/heads/main"]}},
    }  # fmt: skip
    data = GitHubData(rulesets=[ruleset("dev", both), ruleset("v*", ["Unit"]), deletion])
    items = [row("ROAD-1", "next", "committed"), row("ROAD-2", "open decision", "committed", "me")]
    items[0].detail = "Deletion-only ruleset on dev"
    items[1].detail = "Add the two Add-on image jobs to the required checks on dev"
    findings._drift([], items, data, project())
    assert items[0].overtaken and "restrict-deletion" in items[0].checked
    assert not items[1].overtaken and items[1].checked.endswith("Still missing on: v*.")
    # Who may go around a rule is hidden from most credentials. Then nothing is claimed.
    hidden = {k: v for k, v in deletion.items() if k != "bypass_actors"}
    items[0].checked = ""
    items[0].overtaken = False
    findings._drift([], items[:1], GitHubData(rulesets=[hidden]), project())
    assert not items[0].overtaken


def test_without_sources_no_health_check_passes() -> None:
    found = health.checks(
        CiSummary("unknown"), CiSummary("unknown"), [], [], [], [],
        findings.protections(GitHubData(), project()), project(), Journal(),
    )  # fmt: skip
    assert {c.result for c in found} == {"unknown"}
    assert all(c.rule and c.evidence for c in found)
