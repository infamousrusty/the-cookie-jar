"""Security and maintenance findings, each from evidence that can be opened.

A rule reports what it saw. Where the evidence is missing it says nothing here; the
missing source shows on the Sources page and as "not known" in the health checks.
"""

from __future__ import annotations

import re
from typing import Any

from ..collect.git import Checkout
from ..collect.github import GitHubData
from ..model import (
    Branch,
    Dependency,
    Finding,
    Origin,
    Owner,
    Pull,
    Release,
    RoadmapItem,
    Severity,
    Workflow,
)
from ..settings import Project

SSDF = "https://csrc.nist.gov/pubs/sp/800/218/final"
SCORECARD = "https://github.com/ossf/scorecard/blob/main/docs/checks.md"
REFERENCES: dict[str, dict[str, str]] = {
    "owasp-components": {
        "name": "OWASP Top 10: vulnerable and outdated components",
        "url": "https://owasp.org/www-project-top-ten/",
    },
    "ssdf-pw4": {"name": "NIST SSDF PW.4: reuse well-secured software", "url": SSDF},
    "ssdf-rv1": {"name": "NIST SSDF RV.1: identify vulnerabilities continuously", "url": SSDF},
    "ssdf-ps1": {"name": "NIST SSDF PS.1: protect code from unauthorised change", "url": SSDF},
    "ssdf-pw8": {"name": "NIST SSDF PW.8: test executable code", "url": SSDF},
    "scorecard-pins": {
        "name": "OpenSSF Scorecard: Pinned-Dependencies",
        "url": f"{SCORECARD}#pinned-dependencies",
    },
    "scorecard-review": {
        "name": "OpenSSF Scorecard: Code-Review",
        "url": f"{SCORECARD}#code-review",
    },
    "scorecard-branch": {
        "name": "OpenSSF Scorecard: Branch-Protection",
        "url": f"{SCORECARD}#branch-protection",
    },
    "github-actions": {
        "name": "GitHub: secure use of Actions",
        "url": "https://docs.github.com/en/actions/reference/security/secure-use",
    },
    "slsa": {"name": "SLSA: supply-chain levels", "url": "https://slsa.dev/spec/v1.0/"},
    "cis-docker": {
        "name": "CIS Docker Benchmark, section 4: images",
        "url": "https://www.cisecurity.org/benchmark/docker",
    },
    "ha-apps": {
        "name": "Home Assistant: app security",
        "url": "https://developers.home-assistant.io/docs/add-ons/security",
    },
}
RANK: dict[str, int] = {
    "critical": 0, "high": 1, "medium": 2, "unknown": 3, "low": 4, "info": 5,
}  # fmt: skip


def _find(
    name: str, title: str, severity: Severity, area: Any, component: str, evidence: str,
    remediation: str, owner: Owner, origin: Origin, *references: str,
) -> Finding:  # fmt: skip
    return Finding(
        f"FIND-{name}", title, severity, area, component, evidence, remediation, owner, origin,
        [REFERENCES[r] for r in references],
    )  # fmt: skip


def collect(
    checkout: Checkout,
    data: GitHubData,
    dependencies: list[Dependency],
    unmentioned: set[str],
    workflows: list[Workflow],
    recurring: list[dict[str, Any]],
    branches: list[Branch],
    pulls: list[Pull],
    releases: list[Release],
    roadmap: list[RoadmapItem],
    project: Project,
) -> list[Finding]:
    found = [
        *_vulnerable(dependencies),
        *_alerts(data, project),
        *_pins(checkout, dependencies, project),
        *_ageing(dependencies, unmentioned),
        *_rulesets(data, project),
        *_workflows(checkout, workflows, recurring, project),
        *_leftovers(branches, project),
        *_drift(releases, roadmap, data, project),
        *_coverage(checkout, project),
    ]
    for finding in found:
        _open_changes(finding, pulls)
        _planned(finding, roadmap)
    return sorted(found, key=lambda f: (RANK[f.severity], f.id))


def _planned(finding: Finding, roadmap: list[RoadmapItem]) -> None:
    """A finding that the roadmap has a row for is that row's work, not a second task."""
    words = {
        "FIND-outdated-": finding.id.removeprefix("FIND-outdated-") + " ",
        "FIND-ruleset-bypass": "Ruleset bypass",
    }
    for start, word in words.items():
        if not finding.id.startswith(start):
            continue
        for item in roadmap:
            if item.commitment != "done" and word.lower() in item.title.lower():
                finding.status = "planned"
                finding.status_note = f"The roadmap has it as {item.id}, “{item.status}”. " + (
                    f"Trigger: {item.trigger}" if item.trigger else ""
                )
                return


def _open_changes(finding: Finding, pulls: list[Pull]) -> None:
    """Say which open pull requests touch the file, without claiming that they fix it."""
    where = finding.component.split(" ")[0]
    touching = [f"#{p.number}" for p in pulls if p.state == "open" and where in p.files]
    if touching:
        finding.status_note = f"Open pull requests change this file: {', '.join(touching)}."


def _vulnerable(dependencies: list[Dependency]) -> list[Finding]:
    result = []
    for item in dependencies:
        if not item.vulnerabilities:
            continue
        worst = min((v.severity for v in item.vulnerabilities), key=lambda s: RANK[s])
        fixed = sorted({f for v in item.vulnerabilities for f in v.fixed_in})
        names = ", ".join(
            next((a for a in [v.id, *v.aliases] if a.startswith("CVE-")), v.id)
            for v in item.vulnerabilities[:6]
        )
        result.append(
            _find(
                f"vulnerable-{item.name}-{item.parents[0].split('/')[0]}".lower(),
                f"{item.name} {item.resolved} has {len(item.vulnerabilities)} known "
                f"vulnerabilit{'y' if len(item.vulnerabilities) == 1 else 'ies'}",
                worst,
                "security",
                item.id.split("@", 1)[1],
                f"{names}. {item.scan_detail}. "
                + ("It ships to users." if item.shipped else "It is a tool; it does not ship."),
                f"Move to a version with the corrections: {', '.join(fixed)}."
                if fixed
                else "No corrected version is named. Assess whether the affected part is used.",
                "claude",
                item.origin,
                "owasp-components",
                "ssdf-rv1",
            )
        )
    return result


def _alerts(data: GitHubData, project: Project) -> list[Finding]:
    result = []
    for name, rows, page in (
        ("dependabot", data.dependabot, "security/dependabot"),
        ("code-scanning", data.code_scanning, "security/code-scanning"),
        ("secret-scanning", data.secret_scanning, "security/secret-scanning"),
    ):
        if not rows:
            continue
        secret = name == "secret-scanning"
        words = [
            str(((r.get("security_advisory") or r.get("rule") or {}).get(key)) or "")
            for r in rows
            for key in ("severity", "security_severity_level")
        ]
        worst: Severity = "unknown"
        for word in ("critical", "high", "medium", "low"):
            if word in words:
                worst = word
                break
        result.append(
            _find(
                f"alerts-{name}",
                f"{len(rows)} open {name.replace('-', ' ')} alert{'s' if len(rows) > 1 else ''}",
                "critical" if secret else worst,
                "security",
                "repository",
                f"GitHub lists {len(rows)} open.",
                "Revoke and replace the credential first, then close the alert."
                if secret
                else "Work through the alerts; dismiss one only with a reason.",
                "me" if secret else "claude",
                Origin(f"github.{name.replace('-', '_')}", f"{project.web}/{page}"),
                "ssdf-rv1",
            )
        )
    return result


def _pins(checkout: Checkout, dependencies: list[Dependency], project: Project) -> list[Finding]:
    result = []
    for item in dependencies:
        path = item.id.split("@", 1)[-1]
        if item.ecosystem == "Container" and item.pinned == "tag":
            result.append(
                _find(
                    f"image-tag-{path.split('/')[0]}",
                    f"{item.name}:{item.declared} is named by its tag only",
                    "medium",
                    "supply chain",
                    path,
                    "The tag can be moved to other content. The project's own rule is tag and "
                    "digest (CONTRIBUTING.md).",
                    "Name the digest beside the tag, and let Dependabot move both.",
                    "claude",
                    item.origin,
                    "scorecard-pins",
                    "cis-docker",
                    "slsa",
                )
            )
        if item.ecosystem == "GitHub Actions" and item.pinned != "commit":
            result.append(
                _find(
                    f"action-tag-{item.name.replace('/', '-').lower()}",
                    f"{item.name} is not pinned to a commit",
                    "high",
                    "supply chain",
                    path,
                    f"It is used as {item.declared}, which its publisher can move.",
                    "Pin it to a full commit SHA with the version in a comment.",
                    "claude",
                    item.origin,
                    "github-actions",
                    "scorecard-pins",
                )
            )
    loose = []
    for path in checkout.files:
        if re.fullmatch(r"(\.github/.+\.ya?ml|(bridge|addon)/Dockerfile)", path):
            text = re.sub(r"\\\n", " ", checkout.text(path) or "")
            for line in text.splitlines():
                if (
                    re.search(r"\bpip3? install\b", line)
                    and "--require-hashes" not in line
                    and not line.lstrip().startswith("#")
                ):
                    loose.append(path)
    if loose:
        files = sorted(set(loose))
        result.append(
            _find(
                "pip-without-hashes",
                f"{len(loose)} pip installs in CI and images do not check hashes",
                "medium",
                "supply chain",
                files[0],
                "Without --require-hashes: " + ", ".join(files) + ".",
                "Install from locks with a hash for every file, as the app image already does.",
                "claude",
                Origin("git.files", project.file_url(files[0])),
                "scorecard-pins",
                "ssdf-pw4",
                "slsa",
            )
        )
    return result


def _ageing(dependencies: list[Dependency], unmentioned: set[str]) -> list[Finding]:
    result, reported = [], set()
    for item in dependencies:
        if item.ecosystem != "PyPI":
            continue
        path = item.id.split("@", 1)[1]
        if item.shipped and item.resolved and item.update == "outdated" and item.direct:
            major = item.resolved.split(".")[0] != item.latest.split(".")[0]
            result.append(
                _find(
                    f"outdated-{item.name}",
                    f"{item.name} is at {item.resolved}; {item.latest} is out",
                    "medium" if major else "low",
                    "maintenance",
                    path,
                    f"PyPI's newest release is {item.latest}"
                    + (", a different major version." if major else "."),
                    "Plan the move and test it on a device: a major version can change behaviour."
                    if major
                    else "Raise it with scripts/lock_addon.sh --upgrade.",
                    "claude",
                    item.origin,
                    "owasp-components",
                )
            )
        lapsed = item.maintenance.startswith(("no release", "inactive", "archived"))
        if lapsed and item.direct and item.name not in reported:
            reported.add(item.name)
            result.append(
                _find(
                    f"quiet-{item.name}",
                    f"{item.name}: {item.maintenance}",
                    "low",
                    "maintenance",
                    path,
                    f"Newest release {item.latest}, uploaded {item.latest_released_at[:10]}. "
                    "A finished library can be quiet and sound; nobody may answer a new defect.",
                    "Decide whether to keep it, and note who would correct it if it had to be.",
                    "claude",
                    item.origin,
                    "ssdf-pw4",
                )
            )
        if item.name in unmentioned and f"unused-{item.name}" not in reported:
            reported.add(f"unused-{item.name}")
            result.append(
                _find(
                    f"unmentioned-{item.name}",
                    f"{item.name} may not be needed",
                    "info",
                    "maintenance",
                    path,
                    "No source file, script or workflow names it. That is not proof.",
                    "Check, and take it out if nothing uses it.",
                    "claude",
                    item.origin,
                )
            )
    return result


def _rulesets(data: GitHubData, project: Project) -> list[Finding]:
    result = []
    origin = Origin("github.rulesets", f"{project.web}/rules")
    bypassed, unreviewed = [], []
    for ruleset in data.rulesets or []:
        name = str(ruleset.get("name"))
        always = [a for a in ruleset.get("bypass_actors") or [] if a.get("bypass_mode") == "always"]
        if always and ruleset.get("enforcement") == "active":
            kinds = {str(a.get("actor_type")) for a in always}
            words = {"RepositoryRole": "a repository role", "Integration": "an app"}
            bypassed.append(f"{name} ({', '.join(sorted(words.get(k, k) for k in kinds))})")
        for rule in ruleset.get("rules") or []:
            needed = (rule.get("parameters") or {}).get("required_approving_review_count")
            if rule.get("type") == "pull_request" and needed == 0:
                unreviewed.append(name)
    if bypassed:
        result.append(
            _find(
                "ruleset-bypass",
                "Some actors can always go around the branch rules",
                "medium",
                "configuration",
                "rulesets",
                "Bypass mode “always” on: " + "; ".join(bypassed) + ".",
                "Limit it to what promotion needs, or record the decision again. The roadmap holds "
                "it for the review before launch.",
                "me",
                origin,
                "scorecard-branch",
                "ssdf-ps1",
            )
        )
    if unreviewed:
        result.append(
            _find(
                "no-required-approval",
                "No approval is required before a merge",
                "low",
                "configuration",
                "rulesets",
                "Required approvals are 0 on: " + ", ".join(unreviewed) + ". The governance page "
                "records this as the accepted risk of a project with one maintainer.",
                "Require one approval as soon as there is a second maintainer.",
                "me",
                origin,
                "scorecard-review",
                "ssdf-ps1",
            )
        )
        result[-1].status = "accepted"
    return result


def _workflows(
    checkout: Checkout,
    workflows: list[Workflow],
    recurring: list[dict[str, Any]],
    project: Project,
) -> list[Finding]:
    result = []
    for workflow in workflows:
        text = checkout.text(workflow.path) or ""
        short = workflow.path.rsplit("/", 1)[1].split(".")[0]
        if not re.search(r"^permissions:", text, re.M):
            result.append(
                _find(
                    f"permissions-{short}",
                    f"{workflow.name} does not limit its token",
                    "medium",
                    "security",
                    workflow.path,
                    "There is no permissions block at the top of the file.",
                    "Start from read-only or none, and grant more in the job that needs it.",
                    "claude",
                    workflow.origin,
                    "github-actions",
                )
            )
        if "pull_request_target" in workflow.triggers:
            result.append(
                _find(
                    f"target-trigger-{short}",
                    f"{workflow.name} runs on pull_request_target",
                    "high",
                    "security",
                    workflow.path,
                    "It has the base repository's token while handling somebody else's changes.",
                    "Use pull_request, or never check out the changes in that job.",
                    "claude",
                    workflow.origin,
                    "github-actions",
                )
            )
        if workflow.registered is False:
            timed = [t for t in ("schedule", "workflow_dispatch") if t in workflow.triggers]
            result.append(
                _find(
                    f"never-ran-{short}",
                    f"{workflow.name} has never run",
                    "low",
                    "quality",
                    workflow.path,
                    f"GitHub does not know it yet. It starts by {' and '.join(timed)}, which "
                    f"GitHub offers for files on {project.release_branch} only."
                    if timed
                    else "GitHub does not know it yet.",
                    f"It can run once it is on {project.release_branch}. Check its first run then.",
                    "claude",
                    workflow.origin,
                    "ssdf-pw8",
                )
            )
    for number, row in enumerate(recurring, 1):
        if row["passed_since"] or row["by_design"]:
            continue
        result.append(
            _find(
                f"recurring-{number}",
                f"{row['workflow']}: {row['job']} keeps failing",
                "high",
                "quality",
                row["workflow"],
                f"{row['count']} runs failed at “{row['step']}”, last on {row['last_at'][:10]}, "
                "and no run has passed since.",
                "Find the cause in the last failed run and correct it.",
                "claude",
                Origin("github.actions", row["last_url"], row["last_at"]),
                "ssdf-pw8",
            )
        )
    return result


def _leftovers(branches: list[Branch], project: Project) -> list[Finding]:
    gone = [b for b in branches if b.state in {"leftover", "stale"}]
    if not gone:
        return []
    return [
        _find(
            "leftover-branches",
            f"{len(gone)} branch{'es are' if len(gone) > 1 else ' is'} left over",
            "info",
            "maintenance",
            "branches",
            " ".join(f"{b.name}: {b.note}" for b in gone),
            "Delete the ones whose work is finished or given up.",
            "me",
            Origin("github.branches", f"{project.web}/branches"),
        )
    ]


def _drift(
    releases: list[Release], roadmap: list[RoadmapItem], data: GitHubData, project: Project
) -> list[Finding]:
    """Rows of the roadmap that another source has overtaken. Marks them, and reports."""
    result = []
    tags = {r.tag for r in releases if not r.draft}
    for item in roadmap:
        if item.commitment == "done":
            continue
        cut = re.match(r"Cut (v\d[\w.-]*\w)", item.detail)
        if cut and cut.group(1) in tags:
            item.checked, item.overtaken = f"{cut.group(1)} is published.", True
        elif item.detail.startswith("Deletion-only ruleset"):
            item.checked = _deletion_only(data, project)
            item.overtaken = bool(item.checked)
        elif re.match(r"Add the two Add-on image jobs to the required checks", item.detail):
            item.checked, item.overtaken = _image_jobs(data)
        if item.checked:
            result.append(
                _find(
                    f"roadmap-{item.id.removeprefix('ROAD-')}",
                    f"The roadmap is behind: {item.title}",
                    "low",
                    "maintenance",
                    project.roadmap,
                    f"The row says “{item.status}”. {item.checked}",
                    "Mark the row as done." if item.overtaken else "Say in the row what is left.",
                    "claude",
                    item.origin,
                )
            )
    return result


def _deletion_only(data: GitHubData, project: Project) -> str:
    for ruleset in data.rulesets or []:
        kinds = {r.get("type") for r in ruleset.get("rules") or []}
        named = ((ruleset.get("conditions") or {}).get("ref_name") or {}).get("include") or []
        covered = all(f"refs/heads/{name}" in named for name in project.promotion)
        # Without the list of bypass actors nothing can be said about it.
        if kinds == {"deletion"} and covered and ruleset.get("bypass_actors") == []:
            return f"The ruleset “{ruleset.get('name')}” does this, with no bypass actor."
    return ""


def _image_jobs(data: GitHubData) -> tuple[str, bool]:
    have: list[str] = []
    lack: list[str] = []
    for ruleset in data.rulesets or []:
        required = [
            str(c.get("context"))
            for r in ruleset.get("rules") or []
            if r.get("type") == "required_status_checks"
            for c in (r.get("parameters") or {}).get("required_status_checks") or []
        ]
        if required:
            both = len([c for c in required if c.startswith("Add-on image")]) >= 2
            (have if both else lack).append(str(ruleset.get("name")))
    if not have:
        return "", False
    left = f" Still missing on: {', '.join(lack)}." if lack else ""
    return f"Both are required on: {', '.join(have)}.{left}", not lack


def _coverage(checkout: Checkout, project: Project) -> list[Finding]:
    text = checkout.text("pyproject.toml") or ""
    block = re.search(r"^omit = \[(.*?)^\]", text, re.S | re.M)
    left_out = re.findall(r'^\s+"(\*/[^"]+)"', block.group(1), re.M) if block else []
    if not left_out:
        return []
    line = text[: block.start()].count("\n") + 1 if block else 0
    return [
        _find(
            "coverage-omits",
            f"{len(left_out)} parts of the bridge are outside its coverage gate",
            "low",
            "quality",
            "pyproject.toml",
            "Left out: " + ", ".join(left_out) + ". The file gives the reason: they need a "
            "Bluetooth or serial peer.",
            "Bring each in as it gains tests with a simulated peer.",
            "claude",
            Origin("git.files", project.file_url("pyproject.toml", line)),
            "ssdf-pw8",
        )
    ]


def protections(data: GitHubData, project: Project) -> list[dict[str, str]]:
    """GitHub's security settings, each on, off, or not readable with this credential."""
    settings = (data.repository or {}).get("security_and_analysis") or {}
    page = f"{project.web}/settings/security_analysis"
    result = []
    for key, name in (
        ("secret_scanning", "Secret scanning"),
        ("secret_scanning_push_protection", "Push protection for secrets"),
        ("secret_scanning_non_provider_patterns", "Secret scanning for generic patterns"),
        ("secret_scanning_validity_checks", "Validity checks for found secrets"),
        ("dependabot_security_updates", "Dependabot security updates"),
    ):
        status = (settings.get(key) or {}).get("status")
        state = {"enabled": "on", "disabled": "off"}.get(str(status), "not known")
        result.append({"name": name, "state": state, "detail": "", "url": page})
    for name, rows in (
        ("Dependabot alerts", data.dependabot),
        ("Code scanning alerts", data.code_scanning),
        ("Secret scanning alerts", data.secret_scanning),
    ):
        result.append(
            {
                "name": name,
                "state": "not known" if rows is None else f"{len(rows)} open",
                "detail": "This credential may not read them." if rows is None else "",
                "url": f"{project.web}/security",
            }
        )
    for ruleset in data.rulesets or []:
        rules = sorted(str(r.get("type")).replace("_", " ") for r in ruleset.get("rules") or [])
        result.append(
            {
                "name": f"Ruleset {ruleset.get('name')} ({ruleset.get('target', 'branch')})",
                "state": "on" if ruleset.get("enforcement") == "active" else "off",
                "detail": ", ".join(rules),
                "url": f"{project.web}/rules/{ruleset.get('id')}",
            }
        )
    return result
