# Security Policy

This repository builds a Home Assistant-controlled reconnaissance fleet around
the "Biscuit" family of devices. It includes a security-sensitive BLE/command
protocol parser and a **gated offensive-command surface**. Treat it as a
security tool and read `docs/security.md` (threat model) and
`docs/legal-compliance.md` (lawful-use rules) before use.

## Reporting a vulnerability

**Do not open a public issue for a security vulnerability.**

Report privately via GitHub's **"Report a vulnerability"** button on the
repository's **Security** tab (Private Vulnerability Reporting). If that is not
enabled, ask the maintainer to enable it (Settings → Code security → Private
vulnerability reporting) before disclosing.

Please include: affected component and version, reproduction steps, impact, and
any suggested remediation. You will receive an acknowledgement; coordinated
disclosure timelines are agreed case by case.

A confirmed exposed credential is treated as an incident: it is **revoked and
rotated**, not merely removed from the latest commit (git history retains it).

## Supported versions

The project is pre-1.0 and single-maintainer. Only the latest `main` is
supported; there are no backported security fixes to older revisions yet.

| Version | Supported |
| ------- | --------- |
| `main`  | ✅ |
| tagged pre-releases | ⚠️ latest only |

## Security controls in CI

Every pull request and push to `main` runs, as independent gates:

- **Secret scanning** — Gitleaks (full git history on scheduled/`main` runs).
- **Python SAST** — Bandit (`security.yml`).
- **Static analysis / typing** — Ruff + mypy (`ci.yml`).
- **Workflow security** — actionlint + zizmor (`quality.yml`).
- **Supply chain** — all third-party Actions pinned to full-length commit SHAs;
  Dependabot proposes updates (`.github/dependabot.yml`).
- **Least privilege** — workflows default to `permissions: contents: read`.
- **Unit tests + coverage** — pytest with a coverage gate on the
  hardware-independent core.
- **Distribution validation** — hassfest, HACS and the add-on linter
  (`home-assistant.yml`).

See `docs/security/quality-gates.md` for the vulnerability-severity thresholds
that block a merge or release.

## Residual risks (acknowledged)

Per §2.1 of the engineering standard, controls that cannot be fully satisfied
in the current setup are recorded here rather than left implicit:

- **Single maintainer** — independent human review is not always available.
  CODEOWNERS and required status checks still force a review step and
  conversation resolution, but a second reviewer should be added when possible.
- **Private repository without GitHub Advanced Security** — CodeQL, code-scanning
  SARIF ingestion, native secret scanning with push protection, and the
  Dependency Review Action are **not active** on a private repo without GHAS.
  The CI gates above compensate via self-contained tools that fail the build on
  findings. Enabling GHAS (or making the repository public) activates the
  deeper controls; see the checklist below.
- **Web UI binds all interfaces** — required for Home Assistant ingress; the
  add-on exposes no host port. Justified in `bridge/biscuit_bridge/config.py`.
- **Vendor firmware is untrusted** — `firmware/c5-eval/` holds vendor artefacts,
  not our source, and is excluded from scanning.

## Hardening checklist (requires repository-owner action)

The full branch-protection, environment and release-flow specification is in
[docs/security/governance.md](docs/security/governance.md). Summary of what the
owner must configure (cannot be set from a pull request):

- [ ] **Branch protection ruleset** on `main`: require pull requests, require the
      CI / Quality / Security / Home Assistant status checks, dismiss stale
      approvals, require conversation resolution, block force-pushes and
      deletion, require CODEOWNERS review.
- [ ] **Private vulnerability reporting** (Settings → Code security).
- [ ] **Secret scanning + push protection** — requires GHAS on private repos, or
      make the repository public.
- [ ] **CodeQL / code scanning** — requires GHAS on private repos (then enable
      the Priority 2 `codeql.yml`).
- [ ] **Protected deployment environments** (development / staging / production)
      with required reviewers and scoped secrets, before any release automation.
- [ ] **GitHub Pages** — enable if the docs site is to be published
      (`docs.yml` builds it as an artefact until then).
- [ ] **HACS listing prerequisites** — public repository, description, topics, a
      published GitHub release, and a logo submitted to
      `home-assistant/brands` (the `brands` check is currently ignored in CI).
