# Public-release repository setup — follow-along walkthrough

A click-through setup reference for `the-cookie-jar`, taking the repo to a
**public-release** posture to Best Practice / Industry Standard / Defence in
Depth. This is the executable companion to [governance.md](governance.md),
which holds the rationale; the exact values here are accurate to what is on
`main` today.

Do it in one sitting, in this order:
**repo settings → branches → rulesets → environments → first release.**

> **Status for this repository.** Steps 1 to 5a have been carried out: the
> rulesets, the `production` environment, the first release (`v1.0.0-alpha.1`)
> and release immutability are all in place. The repository has been public
> since 14 December 2026; of §1c, the tightened Actions allow-list is still to
> do ([roadmap](../ROADMAP.md)). The live configuration and the open owner
> actions are recorded in [governance.md §2 and §5](governance.md); this page is
> kept as the procedure and its checklist (§6) is left unticked so it can be
> reused.

---

## Read first — two things that bite if skipped

1. **Create the `production` environment *before* the first release**, with its
   deployment-branch restriction set. The `artefacts` job in
   `release-please.yml` binds to `production`; if the environment does not exist
   when a release first runs, GitHub **auto-creates it unprotected**, so the
   `main`/`v*` restriction (the control that actually bites on your plan)
   silently never applied. Do step 4 before step 5, always.

   > **Required reviewers / Wait timer are not available on a private repo on
   > Free/Pro/Team** — they need the repo to be **public** (any plan) or
   > **GitHub Enterprise** for private. On a private solo repo you will see only
   > *Deployment branches and tags*, *Secrets* and *Variables* — no
   > "Deployment protection rules" section. That is expected, and it matters
   > little solo (you would only be approving your own deploy). The meaningful
   > production controls you *do* have are the **`main`/`v*` deployment-branch
   > restriction** plus the **required status checks** on `main` (§3). Making the
   > repo public (§1c) is the clean unlock for the reviewer gate *and* the
   > GHAS/HACS/CodeQL checks.

2. **Single-maintainer residual-review risk.** GitHub does not let you approve
   your own pull request. So while you are the only maintainer, a required
   approval count of **1 — or requiring Code Owner review when you are the sole
   code owner — would block every one of your own merges** (nobody else can
   approve). The workable best-practice posture is **required PR + required
   status checks + conversation resolution, with 0 required approvals and Code
   Owner review off** — you still cannot push to a protected branch directly,
   every change still goes through a PR, and every gate still runs. (If you want
   to keep Code Owner review on, you must add yourself to the ruleset **bypass
   list** so you can still merge — but that weakens the gate; 0-approvals is
   cleaner.) Raise approvals to 1 and turn on Code Owner review the
   day a second maintainer exists (noted at each step below). This gap is a
   recorded, accepted risk.

---

## 1. Repository settings and toggles

### 1a. Settings → General → Pull Requests

| Setting | Value | Why |
| --- | --- | --- |
| Allow merge commits | **off** | Squash-only keeps `main` linear and one-commit-per-PR. |
| Allow squash merging | **on** | The single permitted merge method. |
| Allow rebase merging | **off** | — |
| Automatically delete head branches | **on** | Tidies merged feature branches. It also deletes `staging` if a promotion PR is ever merged, because the Admin bypass covers the ruleset's deletion rule; §3a's deletion-only ruleset closes that gap. |
| Allow auto-merge | optional (on) | Lets a PR merge itself once all gates pass; convenient for a solo maintainer. |
| Always suggest updating pull request branches | optional (on) | — |

(Default merge-commit message can stay as "Pull request title and
description".) "Require conversation resolution" is enforced by the ruleset in
§3, not here.

### 1b. Settings → Actions → General

| Setting | Value | Why |
| --- | --- | --- |
| Fork pull request workflows → **Require approval for all external contributors** | **on** | A public repo must not run untrusted fork code without review. |
| Workflow permissions → **Read repository contents and packages permissions** | **on** (default read-only) | Least privilege. Each workflow that needs more requests it explicitly (`contents: write`, etc.); the repo default stays read-only. |
| **Allow GitHub Actions to create and approve pull requests** | **on** | **Required** — `release-please` cannot open its release PR without it. |

#### Actions policy — "Allow all" + require SHA

**Chosen while the repository was private, and still in force** until the
allow-list below replaces it: leave **Actions permissions** on **"Allow all
actions and reusable workflows"**, and tick **Require actions to be pinned to a
full-length commit SHA**. Every action in every workflow is already pinned to a
full 40-char SHA, so the SHA requirement simply enforces the posture that is
already in place and breaks nothing; `zizmor` (a required check in
`quality.yml`) independently audits the workflows for unpinned actions.

> **Why not "Allow select actions" + an allow-list here?** It was tried on this
> repo and it does **not** work: the allow-list's wildcard patterns do not match
> SHA-pinned third-party actions on a private repo. Both documented-valid forms —
> repo-level `anchore/sbom-action@*` and org-level `anchore/*` — were saved live
> and still rejected a SHA-pinned `uses:` with `startup_failure` ("…are not
> allowed… or match the pattern…"), on genuinely fresh runs (ruled out: stale
> re-runs, propagation lag, and the SHA toggle — the refusal persisted with the
> toggle off too). The only allow-list form that would match is an **exact
> 40-char-SHA entry per action**, which deadlocks every Dependabot bump until the
> list is hand-edited. So "Allow all" + require-SHA + `zizmor` is the pragmatic
> private-phase posture: it enforces the property that matters (every action
> pinned to a SHA) without the broken, high-friction allow-list.

**Still to do since the repository went public (§1c): reinstate a tightened
allow-list.** Public is where restricting *which* actions may run matters most
(fork PRs) and is the most likely place the wildcard matching behaves. At that
point switch Actions permissions to **"Allow <owner>, and select non-<owner>,
actions and reusable workflows"**, tick **"Allow actions created by GitHub"**
(covers every `actions/*` and `github/*` used here — `actions/checkout`,
`actions/setup-python`, `actions/upload-artifact`,
`actions/attest-build-provenance`, `actions/dependency-review-action`,
`github/codeql-action`), and add the third-party actions below. **Test the `@*`
wildcard form first; if it is still refused, fall back to the exact 40-char SHA
for each** (accepting the Dependabot-bump maintenance that implies).

```text
DavidAnson/markdownlint-cli2-action@*
anchore/sbom-action@*
aquasecurity/trivy-action@*
frenck/action-addon-linter@*
googleapis/release-please-action@*
hacs/action@*
hadolint/hadolint-action@*
home-assistant/actions@*
lycheeverse/lychee-action@*
ossf/scorecard-action@*
```

### 1c. Settings → Code security (flip these *when you make the repo public*)

On a **public** repo these are free; several of the repo's gated checks
(`Analyze (Python)` / CodeQL, `HACS validation`, `Dependency review`) only work
once they are on.

- **Private vulnerability reporting** — on.
- **Dependabot alerts** — on. **Dependabot security updates** — on.
  (Version-update PRs are already configured in `.github/dependabot.yml`.)
- **Secret scanning** — on, and **Push protection** — on.
- **Code scanning** — the repo ships `codeql.yml` (gated `if: !private`); it
  activates automatically when public. (You may instead enable CodeQL *default
  setup* — pick one, not both.)
- **GitHub Advanced Security** — on where offered (free for public repos).

> While the repo stays **private**, skip §1c; everything below works without
> GitHub Advanced Security. The three GHAS/public-only checks are called out in
> §3.

---

## 2. Branch strategy and creation

A linear **dev → staging → main** promotion path, each a higher gate:

| Branch | Role | Environment | Promoted from |
| --- | --- | --- | --- |
| `dev` | Active integration — feature branches merge here | development | feature branches (PR) |
| `staging` | Release-candidate validation | staging | `dev` (PR) |
| `main` | Released source of truth; releases are tagged here only | production | `staging` (PR) |

Direct pushes are prohibited on all three (enforced in §3). Create `dev` and
`staging` from the current `main`:

```bash
git switch main && git pull
git branch dev main
git branch staging main
git push origin dev staging
```

---

## 3. Rulesets (Settings → Rules → Rulesets)

One ruleset per protected branch. Create them one after another: **main**
first, then **staging** (identical), then **dev**.

### 3a. Click-path (per ruleset)

1. **New ruleset → New branch ruleset.** Name it `main` (then `staging`, `dev`).
2. **Enforcement status: Active.**
3. **Bypass list: leave empty.** (With 0 required approvals you never need to
   bypass your own rules.)
4. **Target branches → Add target → Include by pattern** → the branch name
   (`main` / `staging` / `dev`). For `main` you may instead pick
   "Include default branch".
5. **Rules — tick:**
   - **Require a pull request before merging.**
     - Required approvals: **0** (solo phase; raise to **1** with a second
       maintainer).
     - **Dismiss stale pull request approvals when new commits are pushed.**
     - **Require review from Code Owners**: **off** while solo (you cannot be
       your own code-owner reviewer); **on** with a second maintainer.
     - **Require conversation resolution before merging.**
   - **Require status checks to pass** → **Require branches to be up to date
     before merging**, then add each check in §3c. For each, set the source app
     to **GitHub Actions** (this pins it; see §3d).
   - **Block force pushes.**
   - **Restrict deletions.**
   - **Require linear history.** (Compatible with squash-only.) **Branch
     rulesets only: leave it off on the `v*` tag ruleset.** There it is
     checked against the whole history behind the tag, which contains merge
     commits from before squash-only, so the release workflow could never
     create a tag.
   - **Require signed commits**: optional hardening — see §3e before enabling.
6. **Create.**

Repeat for `staging` (same settings) and `dev` (same; optionally trim the
required-check list to the core CI/lint checks for faster integration — but
identical is simpler and safer).

**Add one more ruleset that nobody can bypass: deletion only.** A bypass actor
bypasses every rule in the ruleset it is listed on, "Restrict deletions"
included, so while the Admin role is a bypass actor on the three rulesets above
(the solo-phase arrangement) an administrator's merge can still auto-delete a
long-lived branch. That is how `staging` was deleted on 14 December 2026
(governance §1b). Rulesets layer and bypass is granted per ruleset, so a second
ruleset closes the gap without touching the first three:

1. **New ruleset → New branch ruleset**, name `long-lived-branches-no-delete`,
   enforcement **Active**.
2. **Bypass list**: leave **empty**.
3. **Target branches**: include `dev`, `staging` and `main`.
4. Tick **Restrict deletions** only. **Create.**

It blocks nothing else: pushes, promotions and merges are still governed by the
per-branch rulesets.

### 3b. Import the JSON instead (equivalent)

Settings → Rules → Rulesets → **New ruleset → Import a ruleset**, and upload the
file below (or `POST` it with `gh api repos/infamousrusty/the-cookie-jar/rulesets
--input main.ruleset.json`). This is the **`main`** ruleset; for `staging` and
`dev` copy it and change only `"name"` and `conditions.ref_name.include`:

- `staging` → `"name": "staging"`, `"include": ["refs/heads/staging"]`
- `dev` → `"name": "dev"`, `"include": ["refs/heads/dev"]`

```json
{
  "name": "main",
  "target": "branch",
  "enforcement": "active",
  "bypass_actors": [],
  "conditions": {
    "ref_name": { "include": ["refs/heads/main"], "exclude": [] }
  },
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    { "type": "required_linear_history" },
    {
      "type": "pull_request",
      "parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": false,
        "require_last_push_approval": false,
        "required_review_thread_resolution": true
      }
    },
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": true,
        "do_not_enforce_on_create": false,
        "required_status_checks": [
          { "context": "Python quality & tests", "integration_id": 15368 },
          { "context": "GitHub Actions validation (actionlint + zizmor)", "integration_id": 15368 },
          { "context": "YAML lint", "integration_id": 15368 },
          { "context": "Markdown lint", "integration_id": 15368 },
          { "context": "Shell lint (ShellCheck + shfmt)", "integration_id": 15368 },
          { "context": "Dockerfile lint (Hadolint) (bridge/Dockerfile)", "integration_id": 15368 },
          { "context": "Dockerfile lint (Hadolint) (addon/Dockerfile)", "integration_id": 15368 },
          { "context": "Secret scan (Gitleaks)", "integration_id": 15368 },
          { "context": "Python SAST (Bandit)", "integration_id": 15368 },
          { "context": "Pattern SAST (Semgrep)", "integration_id": 15368 },
          { "context": "OSV-Scanner (shipped deps; toolchain advisory)", "integration_id": 15368 },
          { "context": "Trivy (deps, config & secrets)", "integration_id": 15368 },
          { "context": "Hassfest (integration manifest/validation)", "integration_id": 15368 },
          { "context": "Add-on linter", "integration_id": 15368 },
          { "context": "ADR validation", "integration_id": 15368 },
          { "context": "Build docs site (MkDocs)", "integration_id": 15368 }
        ]
      }
    }
  ]
}
```

> Squash-only is enforced repo-wide in §1a, so it is not duplicated as a ruleset
> parameter here (that keeps the import portable across API versions). If you
> want it in the ruleset as well, add `"allowed_merge_methods": ["squash"]` to
> the `pull_request` parameters in the UI.

### 3c. Required status-check names (copy exactly)

A **wrong name silently disables that gate** (it waits forever on a check that
never reports, or you simply never added it). These are the real job names on
`main`.

**Baseline — available while the repo is private (17 lines; Hadolint is two):**

- `Python quality & tests`
- `GitHub Actions validation (actionlint + zizmor)`
- `YAML lint`
- `Markdown lint`
- `Shell lint (ShellCheck + shfmt)`
- `Dockerfile lint (Hadolint) (bridge/Dockerfile)`
- `Dockerfile lint (Hadolint) (addon/Dockerfile)`
- `Secret scan (Gitleaks)`
- `Python SAST (Bandit)`
- `Pattern SAST (Semgrep)`
- `OSV-Scanner (shipped deps; toolchain advisory)`
- `Trivy (deps, config & secrets)`
- `Hassfest (integration manifest/validation)`
- `Add-on linter`
- `ADR validation`
- `Build docs site (MkDocs)`

**Add-on image — add to `dev`, `staging`, `main` and the `v*` tag ruleset:**

- `Add-on image (amd64)`
- `Add-on image (aarch64)`

They build the add-on image, run its tests and scan it, each on a runner of its
own architecture (`ubuntu-latest`, `ubuntu-24.04-arm`). They are not in the
importable JSON above; add them in the UI. When you add them to the `v*`
ruleset, add the same two names to the fallback list in
`.github/workflows/release-please.yml` ("Wait for the required checks").

**Images of the radio platform — add to `dev`, `staging` and `main`:**

- `SDR platform images (ubuntu-24.04)`
- `SDR platform images (ubuntu-24.04-arm)`

**Add these once the repo is public / GHAS is on** (they report `skipped` while
private, so adding them early is harmless but gives false assurance — add them
when they actually run):

- `HACS validation (integration)`
- `Analyze (Python)` — CodeQL
- `Dependency review (PR diff)`

**Do not require** `External link check (Lychee)` — it runs on a schedule, not
on the PR, so it is not a merge gate.

### 3d. Pin each check to GitHub Actions (`integration_id: 15368`)

In the UI, when you add a check, a source-app dropdown appears — choose
**GitHub Actions**. In the JSON this is `"integration_id": 15368` (confirmed
from this repo's own check runs). Pinning stops any other app from satisfying a
required check by reporting the same name — a small but real spoofing defence.

### 3e. Signed commits (optional hardening)

`Require signed commits` is good practice but has a sharp edge: **every** commit
that lands on the branch must then be signed, including the local
`Release-As: 1.0.0-alpha.1` commit you will make for the first release (§5), and
any local merge commits. `release-please`'s own commits (via the Actions token)
are signed by GitHub automatically; web-UI squash-merges are too. If you set up
local commit signing (SSH or GPG), add `{ "type": "required_signatures" }` to
each ruleset's `rules` array and tick the box in the UI. If not, leave it off
for now and enable it once signing is configured — it is easy to add later.

---

## 4. Environments (Settings → Environments)

Create three. They gate the promotion/release path and scope secrets so
production credentials never reach ordinary PR testing. **Create `production`
first** (see "Read first").

| Environment | Required reviewers | Wait timer | Deployment branches & tags | Secrets scoped here |
| --- | --- | --- | --- | --- |
| `production` | yourself: the one approval per release | **0** | **Selected**: `main` only, plus tag pattern `v*` | release-signing / production-only secrets |
| `release-image` | none | none | **Selected**: `main` only | none |
| `staging` | optional, same availability | none | **Selected**: `staging` only | staging-scoped secrets |
| `development` | none | none | **Selected**: `dev` only | dev-only / none |
| `dockerhub` *(only if the Docker Hub mirror is enabled)* | none | none | **Selected**: `main` only | the Docker Hub credential only |

> **Availability caveat.** **Required reviewers** and **Wait timer** only exist
> on a **public** repo (any plan) or **GitHub Enterprise** for private. On a
> private Free/Pro/Team repo the environment page shows only *Deployment branches
> and tags*, *Secrets* and *Variables* — there is **no** protection-rules /
> reviewers section, and that is expected, not a misconfiguration. The
> deployment-branch restriction below works on every plan and is the control
> that matters here; the required status checks on `main` (§3) are the other
> half. Public (§1c) unlocks reviewers.

For each: **Deployment branches and tags → Selected branches and tags → Add
rule**, and add the branch (and for `production`, also **Add tag rule** `v*`).
This is what stops a release job running from anywhere but `main`/a release tag,
and it is available on all plans.

**Secrets placement (least privilege):** put any release-signing or
production-publishing secret on **`production` only**. The `artefacts` job in
`release-please.yml` requests `id-token: write` / `attestations: write` for
keyless provenance, so it needs no long-lived signing secret today — only add
one if you introduce extra signing.
Never place a production secret at repo level (it would be readable by every
workflow, including PR runs).

**Add-on image publishing** needs no secret for GHCR. It is switched on by the
repository variable `PUBLISH_ADDON_IMAGE` = `true`, which every release now
needs, and the optional Docker Hub mirror by `DOCKERHUB_IMAGE` plus the
`dockerhub` environment above. The GHCR package must be public for hosts to
pull it. The full owner steps, including the package settings to check after
the first publish, are in [image publishing](image-publishing.md).

---

## 5. First release — `v1.0.0-alpha.1`

Only after **PR #3 is merged to `main`** and §4's `production` environment
exists with you as reviewer:

```bash
git switch main && git pull
git commit --allow-empty \
  -m "chore: release 1.0.0-alpha.1" \
  -m "Release-As: 1.0.0-alpha.1"
git push
```

`release-please` opens a release PR for exactly `v1.0.0-alpha.1`. Merge it → a
**draft** pre-release is created (no tag yet) → the `artefacts` job in
`release-please.yml` runs behind the `production` deployment gate, attaches the
integration zip, the bridge tarball, `SHA256SUMS` and both SBOMs (CycloneDX +
SPDX) to the draft, verifies them, waits for the released commit's required
checks, **creates the `v1.0.0-alpha.1` tag** and then **publishes** the release.
The build-provenance attestation is skipped while the repository is private and
returns automatically when it is public. If that job fails, use **"Re-run failed
jobs"** (not a whole-workflow re-run) to retry against the same draft.
Releases cut after the add-on packaging change also carry the add-on bundle
(`the-cookie-jar-addon-<version>.tar.gz`): six assets, and the job refuses to
publish with fewer.
Subsequent releases stay on the alpha line (`-alpha.2`, `-alpha.3`…) because the
config uses the `prerelease` versioning strategy; set `"prerelease": false` in
`release-please-config.json` when you are ready for the stable `1.0.0`. Full
detail in [governance.md §4a](governance.md).

> **This section describes the first release only.** It was cut when the
> release PR still targeted `main`. Every later release follows
> [governance.md §4](governance.md): the release PR targets `dev`, is promoted
> `dev → staging → main`, and the release is created when its commit reaches
> `main`. A `Release-As` commit, if one is ever needed again, goes into `dev`.
>
> **Do this first run with release immutability OFF.** The pipeline has not run
> end-to-end before; keep the first alpha recoverable. Once you have confirmed
> `v1.0.0-alpha.1` published with all its assets, turn immutability on.

---

### 5a. Enable release immutability (after `v1.0.0-alpha.1` is confirmed)

**Settings → General → Releases → Immutable releases → on.** From the next
release (`v1.0.0-alpha.2`) onward, every **published** release's tag and assets
are frozen permanently — a strong supply-chain guarantee. The pipeline is built
for this: it attaches everything while the release is a **draft** and publishes
as the last step, so no asset is ever added to an already-published release
(which immutability rejects with **HTTP 422**). Rationale and the full sequence
are in [governance.md §4b](governance.md).

---

## 6. Verification checklist

- [ ] §1a: merge button is squash-only; head branches auto-delete.
- [ ] §1b: workflow token read-only; "Actions can create/approve PRs" **on**;
      fork PRs require approval; Actions permissions = **"Allow all" + "Require
      full-length commit SHA"** (private phase — the select-actions allow-list is
      deferred to go-public).
- [ ] §2: `dev` and `staging` exist, branched from `main`.
- [ ] §3: three rulesets **Active**; a test PR shows every baseline check as
      **Required**; a direct `git push origin main` is rejected.
- [ ] §3a: deletion-only ruleset on `dev`, `staging` and `main` with an
      **empty** bypass list.
- [ ] §4: `production` exists with the `main`/`v*` deployment restriction —
      **before** any release runs (add yourself as a required reviewer too if
      your plan offers it; on private Free/Pro/Team it won't appear — see §4).
- [ ] §5: first alpha cut; published release shows the integration zip, bridge
      tarball, `SHA256SUMS` and both SBOMs (plus the provenance attestation
      once the repository is public).
- [ ] §5a: release immutability turned **on**.
- [ ] §1c (on going public): GHAS, secret scanning + push protection,
      Dependabot alerts/updates, private vulnerability reporting all on; then
      add the three public-only checks to each ruleset (§3c).
- [ ] When a second maintainer joins: raise required approvals to **1** and turn
      on **Require review from Code Owners** in all three rulesets.
