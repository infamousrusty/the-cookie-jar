"""The release workflow's human gate and where each job may run.

A release has exactly one approval: the ``production`` environment on the job
that creates the tag and publishes the immutable release. These tests pin that
shape so a later edit cannot quietly add approval rounds to the image jobs, or
remove the gate from the publishing job, or let an image job run before the
release exists.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = yaml.safe_load(
    (REPO / ".github" / "workflows" / "release-please.yml").read_text(encoding="utf-8")
)
JOBS = WORKFLOW["jobs"]
IMAGE_JOBS = ("addon-image", "addon-image-index")


def _needs(job: str) -> set[str]:
    needs = JOBS[job].get("needs", [])
    return {needs} if isinstance(needs, str) else set(needs)


def _upstream(job: str) -> set[str]:
    seen: set[str] = set()
    todo = [job]
    while todo:
        for parent in _needs(todo.pop()):
            if parent not in seen:
                seen.add(parent)
                todo.append(parent)
    return seen


def test_only_the_publishing_job_asks_for_the_production_approval():
    gated = sorted(name for name, job in JOBS.items() if job.get("environment") == "production")
    assert gated == ["artefacts"]


def test_the_publishing_job_is_the_only_one_that_can_write_the_release():
    writers = sorted(
        name for name, job in JOBS.items() if job.get("permissions", {}).get("contents") == "write"
    )
    # `release` drafts the release and `release-pr` maintains the release PR;
    # neither can tag or publish. `artefacts` tags and publishes, behind the gate.
    assert "artefacts" in writers
    assert not set(writers) & {*IMAGE_JOBS, "addon-image-dockerhub"}


def test_image_jobs_run_after_the_release_and_in_their_own_environment():
    for name in IMAGE_JOBS:
        assert JOBS[name]["environment"] == "release-image", name
        assert "artefacts" in _upstream(name), name
        assert "secrets." not in yaml.safe_dump(JOBS[name]), name


def test_the_docker_hub_credential_stays_in_its_own_environment():
    mirror = JOBS["addon-image-dockerhub"]
    assert mirror["environment"] == "dockerhub"
    assert "addon-image-index" in _upstream("addon-image-dockerhub")
    others = {name: job for name, job in JOBS.items() if name != "addon-image-dockerhub"}
    assert not any("DOCKERHUB_TOKEN" in yaml.safe_dump(job) for job in others.values())


def test_dependabot_never_opens_pull_requests_against_a_mirror_branch():
    # main and staging move only by fast-forward promotion. A squash merge
    # into either writes a commit dev lacks, and promotion is then refused.
    config = yaml.safe_load((REPO / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    assert config["updates"], "no update entries"
    for entry in config["updates"]:
        assert entry.get("target-branch") == "dev", entry["package-ecosystem"]


def test_promote_mints_its_token_from_the_client_id_input():
    # `app-id` is deprecated on actions/create-github-app-token and warns on
    # every run. Promote is the only route to staging and main, so the legacy
    # variable stays as a fallback: a missing Client ID must not lock it out.
    promote = yaml.safe_load(
        (REPO / ".github" / "workflows" / "promote.yml").read_text(encoding="utf-8")
    )
    mint = [
        step
        for job in promote["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("actions/create-github-app-token@")
    ]
    assert len(mint) == 2, "one token per promotion direction"
    for step in mint:
        inputs = step["with"]
        assert "app-id" not in inputs, step["name"]
        assert inputs["client-id"] == "${{ vars.PROMOTE_APP_CLIENT_ID || vars.PROMOTE_APP_ID }}", (
            step["name"]
        )


def test_the_radio_platform_does_not_appear_in_the_apps_release_notes():
    # The platform in sdr/ has a version of its own later. A change that touches
    # nothing else must not raise the app's version (docs/sdr/README.md).
    config = json.loads((REPO / "release-please-config.json").read_text(encoding="utf-8"))
    assert config["packages"]["."]["exclude-paths"] == ["sdr", "docs/sdr"]
    for path in config["packages"]["."]["exclude-paths"]:
        assert (REPO / path).is_dir(), path
