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
  - Required approvals: **0 while you are the sole maintainer** (GitHub forbids
    self-approval, so **1** — or requiring Code Owner review — would deadlock
    your own merges); raise to **1** when a second maintainer exists.
  - **Dismiss stale approvals** when new commits are pushed.
  - **Require review from Code Owners**: **off while solo** (you cannot be your
    own code-owner reviewer); turn on with a second maintainer. If you want it on
    solo, add yourself to the ruleset **bypass list** so you can still merge.
  - Require conversation resolution before merging.
- Require status checks to pass (and require branches up to date):
  - `Python quality & tests`
  - `GitHub Actions validation (actionlint + zizmor)`
  - `YAML lint`, `Markdown lint`, `Shell lint (ShellCheck + shfmt)`,
    `Dockerfile lint (Hadolint)`
  - `Secret scan (Gitleaks)`, `Python SAST (Bandit)`
  - `Pattern SAST (Semgrep)`
  - `OSV-Scanner (shipped deps; toolchain advisory)`
  - `Trivy (deps, config & secrets)`
  - `Hassfest (integration manifest/validation)`, `Add-on linter`
  - `Build docs site (MkDocs)`, `ADR validation`
  - (once the repo is public / GHAS is on) `HACS validation (integration)`,
    `CodeQL`, `Dependency review (PR diff)`

  > Use the check names exactly as they appear on a recent PR (Settings →
  > Rulesets autocompletes from observed checks). The OSV-Scanner check reports
  > a single status: its toolchain scan is advisory (non-blocking) and does not
  > affect the check result, so it is safe to require.
- **Block force pushes.** **Restrict deletions.**
- **Require signed commits** (recommended).
- **Do not allow bypass** (no administrator bypass where practical).

## 3. Deployment environments (Settings → Environments)

Create three environments. They gate the promotion/release path and scope any
secrets (signing keys, deploy tokens) so production credentials never reach
ordinary PR testing.

| Environment | Protection rules | Secrets |
| --- | --- | --- |
| `development` | Deployment branch rule: `dev` | none / dev-only |
| `staging` | Branch rule: `staging` (+ reviewer if available) | staging-scoped |
| `production` | Deployment branches: `main` + tags `v*` only; **Required reviewers** (the maintainer) + **wait timer** *if available — see note* | release-signing / production only |

> **Required reviewers and wait timers are only available on a public repo (any
> plan) or GitHub Enterprise for private.** On a private Free/Pro/Team repo the
> environment has no protection-rules/reviewers section at all — only deployment
> branches, secrets and variables. The **deployment-branch restriction works on
> every plan** and is the production control that bites here; combined with the
> required status checks on `main` (§2) it is the meaningful gate. Making the
> repo public is the clean unlock for the reviewer gate (and the GHAS/HACS/CodeQL
> checks). See the setup walkthrough's §4 for the step-by-step.

`release.yml` binds its artefact-publishing job to **`production`**, so the
environment must exist **before the first release** — otherwise GitHub
auto-creates it unprotected on first use and even the deployment-branch
restriction never applied. Creating `production` with its `main`/`v*`
restriction up front is the **prerequisite for the release gate to mean
anything**; add required reviewers on top where your plan offers them.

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

### 4a. Pre-release (alpha) track and the initial `v1.0.0-alpha`

`release-please-config.json` is set to `"prerelease": true` with
`"prerelease-type": "alpha"`, so release-please marks GitHub Releases as
pre-releases and tags them `vX.Y.Z-alpha.N`. A pre-release is still a
*published* release, so `release.yml` (checksums, SBOM, provenance, the
`production` gate) runs for it unchanged — no separate pre-release pipeline is
needed.

**Starting semantic versioning cleanly at `1.0.0-alpha.1`** (the repo has no
prior tags, and conventional-commit computation alone would stay on `0.x`):
pin the first version with a `Release-As` commit on `main`, made **after
PR #3 has merged** (do not tag before then):

```bash
git switch main && git pull
git commit --allow-empty \
  -m "chore: release 1.0.0-alpha.1" \
  -m "Release-As: 1.0.0-alpha.1"
git push
```

release-please then opens a release PR for exactly `v1.0.0-alpha.1`. Merging it
tags the pre-release and fires `release.yml` (behind the `production` approval).
After this first tag the manifest tracks `1.0.0-alpha.1`, and subsequent
`feat`/`fix` commits produce `1.0.0-alpha.2`, `…-alpha.3`, and so on
automatically. When the build is ready to leave alpha, set `"prerelease": false`
in the config; the next release becomes the stable `1.0.0`.

## 5. Owner-action checklist

- [ ] Create `dev` and `staging` branches off `main`.
- [ ] Create the three rulesets (§2).
- [ ] Create the three environments with protection (§3), especially
      `production` required reviewers.
- [ ] Add release-signing secrets to the `production` environment only.
- [ ] Enable required signed commits (optional but recommended).
- [ ] Revisit approval count (1 → 2) when a second maintainer joins.
- [ ] After PR #3 merges to `main`, cut `v1.0.0-alpha.1` with the `Release-As`
      commit (§4a), approve the `production` deployment, and confirm the
      release carries `SHA256SUMS`, both SBOMs and the provenance attestation.

See `SECURITY.md` for the GHAS / secret-scanning / CodeQL items that also need
owner action.
