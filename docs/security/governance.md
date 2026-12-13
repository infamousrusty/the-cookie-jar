# Repository governance & release flow

This is the drafted governance specification for `the-cookie-jar`. Most of it
is **applied by the repository owner in GitHub settings** — it cannot be set
from a pull request. Treat this as the authoritative checklist; §2 of the
engineering standard is the source.

> **Single-maintainer residual risk.** This project currently has one
> maintainer, so *independent* human review is not always available. Required
> pull requests, required status checks, CODEOWNERS and conversation resolution
> still apply, and a second reviewer should be added as soon as one exists. The
> absence of independent review is an accepted, recorded risk.

## 1. Branch model & promotion path

A linear **dev → staging → main** flow, defence-in-depth at each gate:

| Branch | Role | Environment | Promoted from | Gate to enter |
| --- | --- | --- | --- | --- |
| `dev` | Active integration | development | feature branches (PR) | CI + Quality + Security + HA checks green; CODEOWNERS review |
| `staging` | Release-candidate validation | staging | `dev` (PR) | all `dev` checks + docs build + HA validation |
| `main` | Released source of truth | production | `staging` (PR) | all `staging` checks + review; release is cut from a tag on `main` |

- Feature work branches from `dev` and is merged back by PR.
- `dev → staging` promotes a release candidate; `staging → main` promotes to
  release. Direct pushes are prohibited on all three.
- Releases are tagged `vX.Y.Z` on `main` only (see §4), never elsewhere.

## 2. Branch-protection rulesets (apply in Settings → Rules → Rulesets)

Create one ruleset per protected branch. Recommended for **`main`** (apply the
same to `staging`, and a lighter variant to `dev`):

- **Target**: `main` (a second ruleset targets `staging`; `dev` gets a lighter
  variant: require a PR and the required checks only).
- Require a pull request before merging:
  - Required approvals: **1** (raise to 2 when a second maintainer exists).
  - **Dismiss stale approvals** when new commits are pushed.
  - **Require review from Code Owners**.
  - Require conversation resolution before merging.
- Require status checks to pass (and require branches up to date):
  - `Python quality & tests`
  - `GitHub Actions validation (actionlint + zizmor)`
  - `YAML lint`, `Markdown lint`, `Shell lint (ShellCheck + shfmt)`,
    `Dockerfile lint (Hadolint)`
  - `Secret scan (Gitleaks)`, `Python SAST (Bandit)`
  - `Hassfest (integration manifest/validation)`, `Add-on linter`
  - `Build docs site (MkDocs)`, `ADR validation`
  - (once the repo is public / GHAS is on) `HACS validation (integration)`,
    `CodeQL`, `Dependency review`
- **Block force pushes.** **Restrict deletions.**
- **Require signed commits** (recommended).
- **Do not allow bypass** (no administrator bypass where practical).

## 3. Deployment environments (Settings → Environments)

Create three environments. They gate the promotion/release path and scope any
secrets (signing keys, deploy tokens) so production credentials never reach
ordinary PR testing.

| Environment | Protection rules | Secrets |
| --- | --- | --- |
| `development` | No required reviewers; deployment branch rule: `dev` | none / dev-only |
| `staging` | Optional reviewer; branch rule: `staging` | staging-scoped |
| `production` | **Required reviewers** (the maintainer); **wait timer** optional; deployment branches: `main` + tags `v*` only | release-signing / production only |

`release.yml` binds its artefact-publishing job to **`production`**, so cutting
a release waits for an explicit approval. Until the environment exists with
protection rules, GitHub auto-creates it unprotected on first use — so creating
`production` with required reviewers is a **prerequisite for the release gate to
mean anything**.

## 4. Release process (automated — see §9 of the standard)

1. Conventional-commit messages on `main` drive **release-please**
   (`release-please.yml`), which maintains `CHANGELOG.md` and opens a release
   PR with the next version.
2. Merging the release PR tags `vX.Y.Z` on `main` and creates a GitHub Release.
3. `release.yml` (on the published release, gated by the `production`
   environment) then:
   - builds the integration zip and the bridge source tarball;
   - produces **SHA-256 checksums** (`SHA256SUMS`);
   - generates an **SBOM** (CycloneDX + SPDX via Syft);
   - produces **build provenance** (GitHub Artifact Attestations, aiming at
     **SLSA Build L2**);
   - uploads all of the above to the release.
4. Do not claim a SLSA level beyond what is actually satisfied.

## 5. Owner-action checklist

- [ ] Create `dev` and `staging` branches off `main`.
- [ ] Create the three rulesets (§2).
- [ ] Create the three environments with protection (§3), especially
      `production` required reviewers.
- [ ] Add release-signing secrets to the `production` environment only.
- [ ] Enable required signed commits (optional but recommended).
- [ ] Revisit approval count (1 → 2) when a second maintainer joins.

See `SECURITY.md` for the GHAS / secret-scanning / CodeQL items that also need
owner action.
