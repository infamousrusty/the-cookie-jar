"""``scripts/lychee_pending_release.sh`` excludes one link, and only for a while.

The link check skips the changelog comparison that ends at a version whose tag
does not exist yet (the window between the release PR merging into dev and the
release being cut on main). These tests pin the three properties that make that
safe: the pattern matches that link and no other, it disappears once the tag
exists, and any failure to find out is an error instead of an exclusion.

``gh`` is replaced by a stub on ``PATH``; the script itself runs for real.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "lychee_pending_release.sh"
NAME = "example-owner/the.repo"
BASE = "https://github.com/example-owner/the.repo/compare"

# Records what it was asked, then answers with $GH_REFS or fails like an outage.
GH_STUB = """\
#!/bin/sh
printf '%s\\n' "$*" > "$ASKED"
[ -z "${GH_FAIL-}" ] || { echo "HTTP 503" >&2; exit 1; }
printf '%s' "$GH_REFS"
"""


@pytest.fixture
def run(tmp_path):
    """Run the script with a stub ``gh`` that answers ``refs`` (or fails)."""
    for tool in ("bash", "jq"):
        assert shutil.which(tool), f"{tool} is required to test {SCRIPT.name}"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    asked = tmp_path / "asked"
    stub = bin_dir / "gh"
    stub.write_text(GH_STUB, encoding="utf-8")
    stub.chmod(0o700)

    def invoke(
        version: object = "1.0.0-alpha.2",
        *,
        refs: tuple[str, ...] = (),
        gh_fails: bool = False,
        repo: str | None = NAME,
        server: str | None = None,
        manifest_text: str | None = None,
    ) -> tuple[int, str, str, str]:
        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            json.dumps({".": version}) if manifest_text is None else manifest_text,
            encoding="utf-8",
        )
        env = {
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "ASKED": str(asked),
            "GH_REFS": "".join(f"{ref}\n" for ref in refs),
        }
        if gh_fails:
            env["GH_FAIL"] = "1"
        if repo is not None:
            env["REPO"] = repo
        if server is not None:
            env["GITHUB_SERVER_URL"] = server
        asked.unlink(missing_ok=True)
        done = subprocess.run(
            [str(SCRIPT), str(manifest)],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        question = asked.read_text(encoding="utf-8").strip() if asked.exists() else ""
        return done.returncode, done.stdout, done.stderr, question

    return invoke


def test_script_is_executable_and_tracked_as_such():
    assert os.access(SCRIPT, os.X_OK)


def test_untagged_release_excludes_only_its_own_comparison(run):
    code, out, _, question = run("1.0.0-alpha.2", refs=("refs/tags/v1.0.0-alpha.1",))
    assert code == 0
    assert question == f"api repos/{NAME}/git/matching-refs/tags/v1.0.0-alpha.2 --jq .[].ref"
    assert out.count("\n") == 1
    pattern = re.compile(out.strip())

    assert pattern.search(f"{BASE}/v1.0.0-alpha.1...v1.0.0-alpha.2")
    for other in (
        f"{BASE}/v1.0.0-alpha.1...v1.0.0-alpha.20",  # a later version with the same prefix
        f"{BASE}/v1.0.0-alpha.1...v1.0.0-alpha.2/extra",
        f"{BASE}/v1.0.0-alpha.1...v1.0.0-alphaX2",  # the dots are literal
        f"{BASE}/v0.1.1...v1.0.0-alpha.1",  # an older release stays checked
        "https://github.com/example-owner/the.repo/releases/tag/v1.0.0-alpha.2",
        "https://github.com/example-owner/theXrepo/compare/v1.0.0-alpha.1...v1.0.0-alpha.2",
        "https://github.com/someone-else/the.repo/compare/v1.0.0-alpha.1...v1.0.0-alpha.2",
        f"https://evil.example/?{BASE}/v1.0.0-alpha.1...v1.0.0-alpha.2",
    ):
        assert not pattern.search(other), other


def test_pattern_is_inert_inside_single_quotes(run):
    # The workflow hands the pattern to the lychee action inside single quotes,
    # and the action evaluates its arguments with the shell.
    _, out, _, _ = run("12.3.4-rc.1")
    assert re.fullmatch(r"[A-Za-z0-9^$\\.\[\]/+:_-]+\n", out), out


def test_existing_tag_means_no_exclusion(run):
    code, out, err, _ = run(
        "1.0.0-alpha.2", refs=("refs/tags/v1.0.0-alpha.2", "refs/tags/v1.0.0-alpha.20")
    )
    assert (code, out, err) == (0, "", "")


def test_a_tag_that_only_shares_the_prefix_does_not_count(run):
    # matching-refs is a prefix search: asking for v1.0.0 also returns these.
    code, out, _, _ = run("1.0.0", refs=("refs/tags/v1.0.0-alpha.1", "refs/tags/v1.0.0-rc.1"))
    assert code == 0 and out.strip().endswith(r"\.\.\.v1\.0\.0$")


def test_an_unanswered_question_is_an_error_not_an_exclusion(run):
    code, out, err, _ = run(gh_fails=True)
    assert code != 0 and out == "" and "503" in err


@pytest.mark.parametrize(
    "version",
    [
        "1.0.0'; touch /tmp/pwned; '",
        "1.0.0 --exclude .*",
        "1.0.0$(id)",
        "1.0.0+build.5",
        "1.0",
        "v1.0.0",
        ".*",
        "",
        7,
        None,
        ["1.0.0"],
    ],
)
def test_an_unexpected_version_is_refused_before_anything_is_asked(run, version):
    code, out, err, question = run(version)
    assert code == 1 and out == "" and question == ""
    assert "lychee_pending_release:" in err


@pytest.mark.parametrize("text", ["", "{}", '{"other": "1.0.0"}', "not json", "[]"])
def test_an_unreadable_manifest_is_refused(run, text):
    code, out, err, question = run(manifest_text=text)
    assert code == 1 and out == "" and question == ""
    assert "lychee_pending_release:" in err


@pytest.mark.parametrize(
    "repo", ["owner", "owner/name/extra", "owner/na me", "owner/name'; id; '", "", None]
)
def test_an_unexpected_repository_name_is_refused(run, repo):
    code, out, _, question = run(repo=repo)
    assert code != 0 and out == "" and question == ""


@pytest.mark.parametrize(
    "server", ["http://github.com", "https://github.com/x", "https://git hub.com", "https://a'b"]
)
def test_an_unexpected_server_is_refused(run, server):
    code, out, _, question = run(server=server)
    assert code == 1 and out == "" and question == ""


def test_another_server_is_used_and_escaped(run):
    code, out, _, _ = run("2.0.0", server="https://git.example.org")
    assert code == 0
    pattern = re.compile(out.strip())
    assert pattern.search("https://git.example.org/example-owner/the.repo/compare/v1.9.0...v2.0.0")
    assert not pattern.search(
        "https://gitXexample.org/example-owner/the.repo/compare/v1.9.0...v2.0.0"
    )
