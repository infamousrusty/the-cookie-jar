# Repository governance & release flow

This is the governance specification for `the-cookie-jar`. Most of it is
**applied by the repository owner in GitHub settings** — it cannot be set from a
pull request. Treat this as the authoritative record of what is configured and
why; §2 of the engineering standard is the source. Where the live configuration
deliberately differs from the target, both are stated.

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
| `staging` | Release-candidate validation | staging | `dev` (fast-forward) | `dev` green; promoted by the **Promote** workflow with direction `dev → staging` |
| `main` | Released source of truth | production | `staging` (fast-forward) | `staging` green **and** Code Owner approval of the promotion PR; promoted by the **Promote** workflow with direction `staging → main`; release cut from a tag on `main` |

- Feature work branches from `dev` and is squash-merged back by PR — the single
  point where one Conventional Commit per feature is created.
- `staging` and `main` are **fast-forward mirrors** of a reviewed `dev` tip:
  promotion advances the branch ref to the exact reviewed commit, so the
  per-feature conventional history reaches `main` intact for release-please and
  all three branches stay on identical SHAs (no divergence, no duplicated
  CHANGELOG, no release-please loop). Squash-merge promotions are deliberately
  **not** used — they would collapse that history and diverge the SHAs.
- Promotions run as a single manual `workflow_dispatch` action with a
  `direction` choice (see §1a). Direct pushes by anyone outside the ruleset
  bypass list are prohibited on all three.
- **`main` only ever moves by fast-forward.** Nothing is merged into `main`
  directly — not even the release commit: the release PR targets `dev` and is
  promoted like any other change (§4). A commit that existed on `main` but not
  on `dev` would fork the branches at the next merge into `dev` and make every
  later fast-forward promotion impossible, so the model admits no such commit.
- Releases are tagged `vX.Y.Z` on `main` only (see §4), never elsewhere.

### 1a. The Promote workflow & the promotion GitHub App

A single manual workflow, `.github/workflows/promote.yml`, performs both
fast-forwards. Dispatch it (**Actions → Promote → Run workflow**) and choose a
`direction`:

- **`dev → staging`** — fast-forwards `staging` to `dev` after checking the move
  is a clean fast-forward and `dev` is green. Low-risk; no confirmation.
- **`staging → main`** — opens (or reuses) a `staging → main` promotion PR, then
  fast-forwards `main` to `staging` only once the move is a clean fast-forward,
  `staging` is green, and the Code Owner has **approved the promotion PR for the
  current `staging` commit**. Run it once to open the PR; approve on GitHub;
  run it again (same direction) to promote. Requires typing `promote` in the
  `confirm` input.

A green **Promote** run means the target now equals the source. A run that did
not promote ends **red** with the reason and the next step in its summary. That
includes the first `staging → main` run, which opens the PR and stops for
approval, and any run after `staging` has moved: GitHub dismisses an approval
when the PR's head changes, so each new `staging` commit needs approving again.

**Nothing is ever merged into `main` or `staging`.** They move only by the
Promote fast-forward. That includes Dependabot: its version updates target
`dev` (`target-branch` in `.github/dependabot.yml`), but its **security**
updates always open against the default branch. Do not merge one there: make
the same bump on `dev` by pull request and close the `main` one once it has
been promoted.

> **The promotion PR is approve-only. Never merge it.** The repository permits
> squash merges only, so the PR's Merge button does not fast-forward: it writes
> a *new* commit on `main` with the same files and a different SHA. `main` and
> `dev` then diverge, every later promotion is refused, and "Automatically
> delete head branches" removes `staging`, because it is the PR's head branch.
> The workflow guards against this twice: the PR's title and body say so, and
> it is opened as a **draft**, which GitHub will not merge but still lets the
> Code Owner approve. Leave it as a draft. Where the plan does not offer draft
> PRs on a private repository the workflow falls back to a normal PR and only
> the wording stands in the way. Recovery is in §1b.

**The workflow is ref-agnostic.** Source and target are fixed by the `direction`
input, not by the dispatch ref, so GitHub's “Use workflow from <branch>”
selector never changes what is promoted. A guard nonetheless **requires the run
to start from `main`** and fails with a clear message otherwise — not because the
selector could redirect the promotion (it cannot), but so the *reviewed* copy of
the workflow definition on `main` is the one that runs (a supply-chain /
defence-in-depth control) and so there is one unambiguous answer to “which
branch?”. This is the project's general pattern: **actions are ref-agnostic by
default; a guard is added only where a specific requirement justifies it, and its
rationale is documented** (here: run the reviewed definition; require a typed
`promote` confirmation and Code Owner review for the production direction only).

A fast-forward is a direct push, which the `staging`/`main` rulesets block for
every actor except those on their bypass list. The default `GITHUB_TOKEN` is
**not** a bypass actor, so the workflow authenticates as a dedicated,
least-privilege **GitHub App** that is on the bypass list. Each direction mints a
token with only the scopes it needs (`dev → staging`: contents; `staging → main`:
contents + pull-requests). The App token is minted per run and expires with the
job; the promotion logic (fast-forward-only via `force=false`, green checks,
Code-Owner approval) is the real gate.

Only the privileged **writes** use the App token: the fast-forward push and the
promotion-PR create/comment. Every **read-only** query — branch tips, the
fast-forward/`compare` check, the source-HEAD green gate, and the promotion-PR
review check — uses the workflow's default `GITHUB_TOKEN` with read-only scopes
(`contents`, `checks`, `pull-requests`). This keeps the App at **Contents + Pull
requests** with no `Checks` permission: reading check-runs with the App token
would otherwise `403` ("Resource not accessible by integration").

The green gate requires exactly the **trunk's (`dev`'s) required status checks**
(read from `dev`'s branch rules, with a baked-in fallback list) for **both**
directions — the per-commit CI contract every commit clears before it lands on
`dev`. `dev`'s set is used even for `staging → main` on purpose: every promoted
commit originates on `dev` and `staging`/`main` are fast-forward mirrors of a
`dev` commit, so "did this SHA pass CI" is exactly "did `dev`'s required checks
pass on it". The `staging`/`main` rulesets additionally require PR-scoped or
environment-gated contexts (`Dependency review`, which is `pull_request`-only;
`Analyze`/CodeQL and `HACS validation`, gated off on a private repo) that can
**never** produce a check-run on a push-promoted SHA — gating a promotion on them
would make it structurally unpassable. Those are enforced where they apply (PRs
into `dev`) and by the rulesets for any non-bypass path; they are not per-commit
CI. **To change the promotion bar, change `dev`'s required checks** — keep that
the single source of truth. The gate also deliberately does **not** gate on
every check-run on the commit: that would count advisory runs off the merge path
(e.g. the external-link check) and the Promote workflow's own check-run, which
lands on the promoted commit because the workflow runs from `main` — so a blanket
gate would be stricter than merge and would gate on itself.

For the gate to find those check-runs, the required CI workflows must have
**actually run on the promoted commit's SHA**. A squash-merge into `dev` creates
a brand-new commit whose SHA never existed during the PR, so the PR's own
check-runs (attached to the PR head SHA) do not carry over. The required CI
workflows therefore trigger on **`push:` to `main` and `dev`** (not only on
`pull_request`), so every commit that lands on `dev` is validated on its own SHA.
Because `staging` and `main` are fast-forward mirrors of a `dev` commit, that
SHA already carries its green check-runs when it reaches them — check-runs are
keyed by SHA, not branch — so re-running CI on `staging`/`main` pushes would be
redundant and is intentionally omitted. **Operational consequence:** after
merging into `dev`, wait for the `dev` push CI to go green before dispatching
Promote; until it finishes the gate reports the checks as pending/missing and
(correctly) refuses.

**Owner setup for the promotion App (one-time):**

1. Create a GitHub App you own (Settings → Developer settings → GitHub Apps →
   New). Give it only these **repository** permissions (least privilege) and
   leave every other permission at **No access** — no account permissions and no
   webhook are needed: **Contents: Read and write** (to fast-forward the branch
   refs) and **Pull requests: Read and write** (to open the `staging → main` PR
   and read its reviews).
2. **Install** the App on `infamousrusty/the-cookie-jar` only (Only select
   repositories → this repo).
3. Add the App as a **bypass actor** on both the `staging` and `main` rulesets
   (Settings → Rules → Rulesets → each ruleset → Bypass list → Add). Do **not**
   add it to the `dev` ruleset — `dev` only ever takes feature PRs.
4. Store its credentials on the repo (Settings → Secrets and variables →
   Actions): a **variable** `PROMOTE_APP_CLIENT_ID` set to the App's Client ID
   (shown on the App's settings page, beginning `Iv`), and a **secret**
   `PROMOTE_APP_PRIVATE_KEY` set to the App's generated private key (the full
   PEM, including the `-----BEGIN…-----` / `-----END…-----` lines). Neither
   identifier is a secret. The older variable `PROMOTE_APP_ID` (the numeric App
   ID) is still read when `PROMOTE_APP_CLIENT_ID` is absent, so an existing
   setup keeps working; delete it once the Client ID is set.

Until the App is installed and these are set, the Promote workflow fails fast at
the token step and no ref is moved.

**One-time bootstrap (first install only).** GitHub only shows a workflow's **Run
workflow** button once the workflow file exists on the repository's **default
branch** (`main`). `promote.yml` is added on `dev` and reaches `main` only via
promotion — a chicken-and-egg: the button cannot appear until the workflow is on
`main`, and the workflow is what would put it there. Break the loop once with a
single fast-forward of `main` to the reviewed `dev` tip (a true fast-forward, not
a force, so it only advances `main` to already-reviewed commits and keeps all
three branches on identical SHAs):

```bash
git fetch origin
git push origin origin/dev:main   # requires a main-ruleset bypass actor
```

After this the **Promote** entry appears in Actions and the normal flow takes
over. This is only needed the first time the promotion tooling is introduced.

### 1b. Recovering a broken mirror

The model in §1 holds only while `staging` and `main` are ancestors of `dev`.
Promote refuses anything else (`compare` must report `identical` or `ahead`) and
names this section in its error. Two failures have a known recovery; both are
consequences of merging a promotion PR instead of approving it.

**`main` (or `staging`) holds a commit that `dev` does not.** First confirm the
stray commit carries nothing unique: `git diff <trunk-commit> <stray-commit>`
must be empty, where `<trunk-commit>` is the `dev` commit that was being
promoted, and no tag or release may point at the stray commit. Then move the
branch back onto the trunk commit, with a lease so that anything newer is not
overwritten:

```bash
git fetch origin
git push --force-with-lease=refs/heads/main:<stray-commit> \
  origin <trunk-commit>:refs/heads/main
```

This is the one sanctioned force-push to `main`. It needs a ruleset bypass
actor, it is the owner's decision each time, and it is not available once a
release has been tagged on the stray commit: at that point the release is
immutable (§4b) and the fix is a forward change through `dev`, not a rewrite.

**`staging` was deleted.** Recreate it at the commit `main` is on (or at the
trunk commit above, if `main` is being moved in the same recovery), then promote
as usual. The `staging` ruleset matches by name and applies to the new branch
immediately:

```bash
git push origin <commit>:refs/heads/staging
```

Afterwards `gh api repos/<owner>/<repo>/compare/main...dev --jq .status` must
report `ahead` or `identical`, and the same for `staging...dev`.

This happened once, on 14 December 2026: promotion PR #29 was merged, which put
a squash commit on `main` and deleted `staging`. Both were recovered as above
before any release was cut from the stray commit.

### 1c. The repository is public

The owner made the repository public on **14 December 2026**, during the alpha.
Everything published since then (images, bundles, release notes) is a public
pre-release. The [roadmap](../ROADMAP.md) had made this step wait for
conditions. This entry was written on 26 December 2026, after the fact, and was
confirmed by the owner when it was merged. It records which of the conditions
were met then or later, and which are still open.

| Condition | State |
| --- | --- |
| Code scanning, secret scanning with push protection, dependency review, build provenance, private vulnerability reporting, required reviewer for a release | In place |
| The first interface retired | Done: its routes answer 404 |
| HACS listing prerequisites | Met |
| Data-protection impact assessment and privacy notice, signed off | **Open** |
| Legal review of the terms of use in `legal/terms/` | **Open** |
| Notice to the device's vendor about the published firmware analysis | Sent on 28 December 2026; no response yet |
| Provenance confirmed for the imported receiver modules and the bundled registry data | **Open** |

**The accepted risk.** Anyone can install a pre-release that handles personal
data and can send attack commands, before a lawyer has reviewed the terms and
the notice. What limits it: attacks are off by default and need three separate
steps; the addresses of Bluetooth devices and Wi-Fi clients are pseudonymised by
default (those of access points, and everything in an upload, are not); the
upload receiver is off by default; the data stays with whoever runs the app, and
nothing is sent to this project; the app is marked experimental in the store;
and [the compliance page](../legal-compliance.md) says what is stored, where and
for how long. This is a record of a decision, not a legal opinion.

**Reviewed again** before the first beta, and at once if the vendor, an
authority or a person concerned objects, or if a release would store or publish
a new kind of personal data.

## 2. Branch-protection rulesets (apply in Settings → Rules → Rulesets)

Four rulesets are active: one per protected branch and one for release tags.

| Ruleset | Target | Pull request rule | Required checks | Other rules |
| --- | --- | --- | --- | --- |
| `dev` | branch `dev` | required; squash only; 0 approvals; stale approvals dismissed; conversation resolution | the 16 per-commit CI contexts below, strict | signed commits; no force-push; no deletion; required deployment `development` |
| `staging` | branch `staging` | as `dev` | the 16, plus the three visibility-gated contexts | as `dev`, with required deployment `staging` |
| `main` | branch `main` | as `dev`, plus **Code Owner review** | as `staging` | as `dev`, with required deployment `production` |
| `v*` | tags `refs/tags/v*` | n/a | the 16, plus `Analyze (Python)`; enforced on tag creation | signed commits; no force-push; no deletion. **Not** "require linear history": see below |

> **No "require linear history" on the tag ruleset.** GitHub evaluates that
> rule over the whole history behind a new tag, and this repository's history
> contains merge commits from before squash-only merging (13 December 2026).
> With the rule on, no release tag can ever be created by the workflow: the
> first automated tag, `v1.0.0-alpha.2`, was refused with "This branch must not
> contain merge commits". Linear history is a branch property and is kept by
> squash-only merging and fast-forward promotion.

**The 16 per-commit CI contexts** (the trunk's required set, and the bar the
Promote gate applies — §1a):

- `Python quality & tests`
- `GitHub Actions validation (actionlint + zizmor)`
- `YAML lint`, `Markdown lint`, `Shell lint (ShellCheck + shfmt)`
- `Dockerfile lint (Hadolint) (bridge/Dockerfile)`,
  `Dockerfile lint (Hadolint) (addon/Dockerfile)`
- `Secret scan (Gitleaks)`, `Python SAST (Bandit)`, `Pattern SAST (Semgrep)`
- `OSV-Scanner (shipped deps; toolchain advisory)`
- `Trivy (deps, config & secrets)`
- `Hassfest (integration manifest/validation)`, `Add-on linter`
- `Build docs site (MkDocs)`, `ADR validation`

`Add-on image (amd64)` and `Add-on image (aarch64)` run on every pull request
and push but are not in the rulesets yet, so they do not gate a merge or a
promotion until the owner adds them ([repo setup §3c](repo-setup.md)).

**The three visibility-gated contexts** — `HACS validation (integration)`,
`Analyze (Python)` (CodeQL) and `Dependency review (PR diff)` — are required on
`staging` and `main`. While the repository was private their jobs were skipped
on a pull request, which satisfied the check; since 14 December 2026 they run,
and gate. They never exist on a push-promoted commit, which is why the Promote
gate uses the 16 and not this longer list (§1a).

> Use the check names exactly as they appear on a recent PR (Settings →
> Rulesets autocompletes from observed checks). The OSV-Scanner check reports
> a single status: its toolchain scan is advisory (non-blocking) and does not
> affect the check result, so it is safe to require.

### Review requirements while there is one maintainer

- **Required approvals: 0.** GitHub forbids self-approval, so requiring 1 would
  deadlock the maintainer's own pull requests. Raise to **1** when a second
  maintainer exists.
- **Code Owner review: on for `main` only.** The only pull requests into `main`
  are promotion PRs (opened by the promotion App, §1a) and release PRs (opened
  by release-please). Neither is authored by the maintainer, so the maintainer
  can review them as Code Owner. It stays off on `dev` and `staging`, where it
  would deadlock ordinary feature PRs; turn it on there with a second
  maintainer.

### Bypass actors — a recorded residual risk

The target is no bypass at all. The live configuration is:

| Ruleset | Bypass actors (mode `always`) |
| --- | --- |
| `dev` | repository Admin role |
| `staging`, `main` | repository Admin role; the promotion GitHub App (§1a) |
| `v*` | repository Admin role |

The App's bypass is by design: a fast-forward is a direct push, and it is how
the Promote workflow advances `staging` and `main` after its own gates pass. The
**Admin-role bypass is a residual risk, accepted for now and to be narrowed**:

- It is currently load-bearing. `dev` and `staging` require a successful
  deployment to the `development` and `staging` environments, and no workflow
  deploys to either (§3), so a merge into those branches can only complete
  through the bypass. Removing the required-deployment rule from `dev` and
  `staging` removes that dependency.
- Mode `always` covers direct pushes, not only pull-request merges, and applies
  to anything acting with the maintainer's credentials — including automation
  run on the maintainer's behalf. Narrowing it to pull requests only on `main`
  is the intended end state once nothing in the routine flow needs a direct
  maintainer push.

## 3. Deployment environments (Settings → Environments)

Create the `production` environment. It gates the **release** path and scopes
release secrets (signing keys, deploy tokens) so production credentials never
reach ordinary PR testing. `staging` and `development` are optional: no workflow
binds to them today, so create them only if a future deploy step needs them.

| Environment | Protection rules | Secrets |
| --- | --- | --- |
| `development` | Deployment branch rule: `dev` | none / dev-only |
| `staging` | Branch rule: `staging` (+ reviewer if available) | staging-scoped |
| `production` | Deployment branches: `main` + tags `v*` only; **Required reviewer**: the maintainer; **wait timer: 0** | release-signing / production only |
| `release-image` | Deployment branches: `main` only; no reviewers, no wait timer | none |
| `dockerhub` | Deployment branches: `main` only. Needed only if the Docker Hub mirror is enabled | the Docker Hub credential, and nothing else |

> **Required reviewers and wait timers are only available on a public repo (any
> plan) or GitHub Enterprise for private.** On a private Free/Pro/Team repo the
> environment has no protection-rules/reviewers section at all — only deployment
> branches, secrets and variables. The **deployment-branch restriction works on
> every plan** and is the production control that bites here; combined with the
> required status checks on `main` (§2) it is the meaningful gate. Making the
> repo public is the clean unlock for the reviewer gate (and the GHAS/HACS/CodeQL
> checks). See the setup walkthrough's §4 for the step-by-step.

**One approval per release.** Only the `artefacts` job uses `production`: it
is the job that creates the tag and publishes the immutable release, so its
approval is the human gate on the one step that cannot be undone. The image
jobs run afterwards in `release-image`, which asks nobody; they publish nothing
that the approved release does not already commit to. A wait timer adds delay
without adding a decision, so it stays at 0.

The `artefacts` job in `release-please.yml` binds to the **`production`**
environment, so the environment must exist **before the first release** —
otherwise GitHub auto-creates it unprotected on first use and even the
deployment-branch restriction never applied. Creating `production` with its
`main`/`v*` restriction up front is the **prerequisite for the release gate to
mean anything**; add required reviewers on top where your plan offers them. This
works because the release job runs on `main`, which `production` lists as an
allowed deployment branch.

The add-on image jobs (§4, step 5) bind to `production` as well and need no
secret: GHCR is written with the workflow token and signing is keyless. The
optional Docker Hub mirror is the one job that reads a stored credential, so
that credential lives in its own **`dockerhub`** environment, declared by that
job alone. Keeping it out of `production` means the jobs that build the
release assets and the image, and run project code while doing so, can never
read it. See [image publishing](image-publishing.md).

> **The `Promote` workflow (§1a) uses no `environment:` — by design.** It always
> runs from `main` (the run-from-main guard), so GitHub would evaluate `main` as
> the *deploying ref* against the target environment's deployment-branch policy:
> a `staging` environment restricted to the `staging` branch therefore **rejects
> the dev → staging promotion before the job runs** ("Branch main is not allowed
> to deploy to staging"). Pinning each environment's deployment branch to `main`
> would satisfy GitHub but is counter-intuitive and buys nothing here — required
> reviewers/wait timers need a public or Enterprise repo, and the App key is a
> repo secret, not environment-scoped. The promotion's real gates are in-workflow
> (run-from-main, typed confirm, clean-FF-only, source-green, Code-Owner approval
> for staging → main) plus the branch rulesets (§2), which still block any
> non-bypass push. If you later want to scope the App key to an environment for
> least privilege, bind the promote job to that environment **and set its
> deployment branch to `main`** (the ref the workflow legitimately runs from).

## 4. Release process (automated — see §9 of the standard)

The whole flow lives in **one workflow, `release-please.yml`**. It follows a
**draft → attach → verify → publish** sequence so it is compatible with GitHub
**release immutability** (see §4b), and it has two modes selected by the branch
that was pushed:

1. **On `dev` (trunk mode).** Conventional-commit messages on `dev` drive
   **release-please**, which maintains `CHANGELOG.md` and keeps a release PR
   open **against `dev`** with the next version. This mode never creates a
   release.
2. **Merging the release PR** (squash, into `dev`) creates the release commit:
   the changelog plus the stamped version files (§4a). It is an ordinary trunk
   commit — it gets push CI on its own SHA and is then promoted
   `dev → staging → main` with the Promote workflow (§1a), passing through
   `staging` like any other change. While it is waiting to be promoted and
   released, release-please opens no further release PR.
3. **On `main` (production mode).** The promotion's push to `main` runs the
   workflow again. A guard first checks that every merged, still-unreleased
   release PR's commit is actually on `main`; if one is not (a promotion that
   stopped short of it), release creation is skipped and the promotion that
   carries it will create the release instead. Otherwise release-please creates
   a **draft** GitHub Release at the release commit (`"draft": true` in
   `release-please-config.json`). A draft has **no git tag yet** and fires no
   `release` event — nothing is public at this point.

   The job **`gateway-image`** then builds the disk image of the
   [gateway](../gateway/README.md) from that commit and tests it in a virtual machine
   (`.github/actions/gateway-image`, the same steps as in `gateway.yml`). What passed is
   handed to the next job. If it fails, nothing is published: "Re-run failed jobs".

4. The gated **`artefacts`** job (same workflow, `needs: [release, gateway-image]`,
   `if: release_created == 'true'`, `environment: production`) then:
   - checks out the **released commit SHA** (the release PR's merge commit,
     now on `main`), because the tag does not exist yet, and verifies it is on
     `main`;
   - builds the integration zip, the bridge source tarball and the add-on
     bundle (`scripts/stage_addon.sh --bundle`, reproducible), and takes the gateway
     image that was tested;
   - produces **SHA-256 checksums** (`SHA256SUMS`);
   - generates an **SBOM** (CycloneDX + SPDX via Syft);
   - produces **build provenance** (GitHub Artifact Attestations, aiming at
     **SLSA Build L2**); it was skipped while the repository was private (see
     `quality-gates.md`);
   - attaches all of the above to the **draft** release (`gh release upload
     --clobber`, which resolves the draft by its stored tag name);
   - verifies the expected assets are present;
   - **waits for the released commit's required checks** (bounded, 15 minutes).
     The `v*` tag ruleset requires the per-commit CI contexts to have passed on
     the commit a release tag points at, enforces that on tag creation, and does
     not list the workflow token as a bypass actor. The commit already passed
     CI on `dev`, but the promotion's push to `main` re-runs the same workflows
     on the same SHA (plus the `main`-only CodeQL context), in parallel with
     this job, so without the wait the tag step is a race against CI. The step
     reads the required set from the active tag rulesets (with a baked-in
     fallback list), proceeds only when every context is green, and fails fast
     if one failed or was cancelled. A release tag therefore never points at a
     commit whose CI has not passed;
   - **creates the `vX.Y.Z` git tag** at the released commit via the git-refs
     API. This is required because publishing a draft through the REST API
     (`gh release edit --draft=false`) does **not** create the tag — it is
     rejected with HTTP 422 *"Published releases must have a valid tag"* (only
     the web UI's Publish button creates the tag on publish). The step is
     idempotent (a re-run leaves an existing tag in place);
   - **publishes** the release (`gh release edit "$TAG" --draft=false`) against
     the now-existing tag.
5. **Add-on image (needs the repository variable `PUBLISH_ADDON_IMAGE` =
   `true`).** The add-on's manifest names the registry image the Supervisor
   pulls, so before the tag is created the `artefacts` job checks that the
   image will be pushed under that name; if not, the release stays a draft.
   After the release is published, three further jobs build, test and scan
   the image for each architecture, push it to GHCR by digest, assemble and
   tag the multi-arch index, sign it (keyless) and verify the signature, and
   optionally mirror it to Docker Hub. They cannot alter the release, but
   until they finish its image is missing, so follow the run to the end.
   Set-up, verification and incident steps:
   [image publishing](image-publishing.md).
6. Do not claim a SLSA level beyond what is actually satisfied.

> **The release PR's own checks need a click.** release-please opens the PR
> with the workflow token, and GitHub does not start workflows for pull requests
> created that way until a maintainer chooses **Approve and run workflows** on
> the PR. Do that before merging so the PR shows its checks. The release commit
> is validated again, on its own SHA, by the push CI on `dev`, and that is what
> the Promote gate and the tag gate read.
>
> **The release PR is kept up to date with `dev` automatically.** release-please
> rewrites its branch only when the changelog changes, so a merge of a type
> hidden from the changelog (`ci`, `docs`, `chore`, `test`) used to leave the
> release PR behind `dev` and unmergeable under the up-to-date rule. The
> `release-pr` job now merges `dev` into the release branch whenever it lacks
> commits from `dev`. That update is made with the workflow token too, so the
> same **Approve and run workflows** click applies to it.

**If the `artefacts` job fails** (leaving an unpublished draft), re-run it with
GitHub's **"Re-run failed jobs"**: this preserves the `release` job's
outputs and retries build → attach → wait → tag → publish against the same
draft. The `--clobber` upload, the check wait, the tag-creation step and the
publish step are idempotent. If the failure was the check wait (a required check
failed, was cancelled or timed out on the released commit), first get that
commit's CI green — re-run the failed workflow on it — and then re-run the
failed job. Do **not** re-run the whole workflow: release-please has already
marked the release PR as released, so it would find nothing to do and skip the
`artefacts` job. There is deliberately no separate manual release workflow:
under immutability a manual rebuild could only ever target a draft, which is
exactly what "re-run failed jobs" already covers.

**Cutting a release, end to end:**

1. Open the release PR on `dev`, choose **Approve and run workflows**, and
   squash-merge it once it is green.
2. Wait for the `dev` push CI on the release commit.
3. Run **Promote** `dev → staging`, then `staging → main`. That run ends red
   asking for approval: approve the promotion PR for the release commit (do
   not merge it) and run `staging → main` again. It promoted only if the run
   is green.
4. The push to `main` creates the draft; the `artefacts` job builds, waits for
   CI, tags and publishes. Nothing needs syncing back afterwards: `dev`,
   `staging` and `main` are already on the release commit.

Other changes may merge into `dev` while a release commit is in flight; they are
simply not part of that release unless they are promoted with it. To keep a
release to exactly what its changelog lists, promote before merging more.

### 4a. Pre-release (alpha) track and the initial `v1.0.0-alpha`

`release-please-config.json` is set to `"prerelease": true` with
`"prerelease-type": "alpha"`, so release-please marks GitHub Releases as
pre-releases and tags them `vX.Y.Z-alpha.N`. The same draft → attach → publish
`artefacts` job (checksums, SBOM, provenance, the `production` gate) runs for a
pre-release unchanged — no separate pre-release pipeline is needed.

**Starting semantic versioning cleanly at `1.0.0-alpha.1`** (the repo had no
prior tags, and conventional-commit computation alone would have stayed on
`0.x`): the first version was pinned with a `Release-As` commit. This is how
`v1.0.0-alpha.1` was cut, when the release PR still targeted `main`; a
`Release-As` footer used today goes on a commit merged into `dev`, where
release-please now reads history:

```bash
git switch main && git pull
git commit --allow-empty \
  -m "chore: release 1.0.0-alpha.1" \
  -m "Release-As: 1.0.0-alpha.1"
git push
```

release-please then opened a release PR for exactly `v1.0.0-alpha.1`, and
merging it produced the draft pre-release that was published as
`v1.0.0-alpha.1`. Since that first tag the manifest tracks `1.0.0-alpha.1`, and
subsequent commits produce `1.0.0-alpha.2`, `…-alpha.3`, and so on
automatically.

**The alpha counter is held by `"versioning": "prerelease"`.** release-please's
default strategy does not do this: from `1.0.0-alpha.1` a `feat` commit bumps
the minor and it proposes `1.1.0-alpha.1`, which implies a stable `1.0.0` that
was never released. With the `prerelease` strategy, while the current version is
a pre-release of `X.0.0` every release — `fix`, `feat` or breaking — increments
only the pre-release number, so the track stays on `1.0.0-alpha.N` until it is
deliberately ended, in one of these two ways. Re-enabling `"prerelease": true` after a
stable release starts the next pre-release line at the following minor or major (for
example `1.1.0-alpha`).

**From alpha to beta.** The strategy never goes from `alpha` to `beta` by itself, and
`"prerelease-type": "beta"` alone does not make it: the next release would be one more
alpha. It takes a `Release-As`:

1. The last alpha has the beta's version in `breaking_versions` (section 4c), and has been
   out for at least two days. The Supervisor then leaves the step into the beta to a person.
2. A pull request into `dev` sets `"prerelease-type": "beta"`. Its description has this block:

   ```text
   BEGIN_COMMIT_OVERRIDE
   chore: go on to the beta

   Release-As: 1.0.0-beta.1
   END_COMMIT_OVERRIDE
   ```

3. The release PR then has to say `1.0.0-beta.1`. If it says anything else, do not merge
   it. After it, `beta.2` and so on follow by themselves.

**From beta to stable.** Set `"prerelease": false` in the config and keep the strategy: the
next release drops the suffix and becomes the stable `1.0.0`. In the same pull request take
`stage: experimental` out of `addon/config.yaml`. The tests allow that while the config and
the version do not say the same, which is until the release PR is merged. List the version
in `breaking_versions` one release earlier if it asks something of the person who updates.

Both steps were tried with release-please 17.13.1 on this configuration.

**One version for every shipped component.** The repository is a single
release-please package, so the release PR also stamps the version into the files
that report it at runtime, via `extra-files` in `release-please-config.json`:

| File | What reads it | Updater |
| --- | --- | --- |
| `custom_components/the_cookie_jar/manifest.json` | Home Assistant (integration version) | `json`, `$.version` |
| `addon/config.yaml` | Supervisor (add-on version and update detection) | `generic`, inline `x-release-please-version` annotation |
| `bridge/biscuit_bridge/__init__.py` | `biscuit_bridge --version` | `generic`, inline annotation |

The add-on manifest is listed as `generic`, never as `yaml` or a bare path:
release-please's YAML updater re-serialises the whole document and would strip
the file's comments. `manifest.json` is kept in the JSON updater's own output
format so a release changes only its version line. `test_version_sync.py` fails
the build if any of these drifts from `.release-please-manifest.json` or drops
out of `extra-files`.

### 4b. Release immutability — enable it *after* the first alpha

> **Status: enabled.** Immutability is on for the repository and
> `v1.0.0-alpha.1` reports as immutable, so every release is frozen on publish.
> The sequencing below is kept as the rationale for how the first release was
> cut and as the procedure for any future repository set up the same way.

GitHub **release immutability** freezes a release's tag and assets permanently
once it is **published**: assets can no longer be added, changed or removed, and
the tag cannot be moved. Attempting to upload an asset to an already-published
immutable release is rejected with **HTTP 422**. This is a strong supply-chain
control — a consumer who records a release's digest can trust it never changes —
and the project's pipeline is built for it: everything is attached while the
release is still a **draft**, and publishing is the final, one-way step.

**Sequencing (recommended):**

1. Cut **`v1.0.0-alpha.1` with immutability OFF.** The pipeline has never run
   end-to-end; the first run is where a bug is most likely, and with
   immutability off a botched asset set is fully recoverable (re-run the
   `artefacts` job, or fix and re-publish). Confirm the published release carries
   all expected assets (zip, bridge tarball, `SHA256SUMS`, both SBOMs, the
   provenance attestation).
2. **Then enable immutability** (repo *Settings → General → Releases*, or the
   repository `immutable_releases` setting). From `v1.0.0-alpha.2` onward every
   published release is frozen.

Enabling immutability *before* the first alpha is defensible — the draft →
attach → publish flow is immutability-safe by design — but it makes the very
first, unproven run unrecoverable: any mistake in the published release can only
be corrected by cutting a new version, never by patching the release. On a
pre-release track that is cheap (bump to `-alpha.2`), so this is a judgement
call; the recommendation above favours proving the mechanism once in a
recoverable state. Do **not** leave immutability off indefinitely — turning it
on is the point of the draft-based pipeline.

### 4c. Releases that ask something of the person who updates

Before a release PR is merged, one question: **does this release change something
that somebody may have built on?** That is an option of the app, the name or the
domain of an entity or action, an MQTT topic or its payload, a stored file that an
older version cannot read, or the oldest Home Assistant it runs on.

If it does:

- the commit says so (`feat!:`), and says what to do in **one** `BREAKING CHANGE:`
  note, which becomes the **BREAKING CHANGES** section in the changelog. The note
  stands in the description of the pull request, in a block of its own:

  ```text
  BEGIN_COMMIT_OVERRIDE
  feat!: the title of the pull request

  BREAKING CHANGE: The whole note, on one line, however long it is.
  END_COMMIT_OVERRIDE
  ```

  Of a note over several lines the changelog may get the last line only.
  release-please reads the block from the pull request, also after the merge, so a
  mistake is put right there. The release PR shows what the changelog will say:
  read it after each merge of such a change;
- the release's version is in `breaking_versions` in `addon/config.yaml`, **and it
  already is in the release before it**. The Supervisor reads the list of the
  release that is installed, not of the one that is offered. It then leaves the
  update to a person, also where automatic updates of the app are switched on. An
  automatic update can take almost two days to arrive (it waits for one, and both
  the store and the updates are looked at every few hours only), so leave at least
  two days between the two releases. Somebody whose system was switched off for
  that time still goes straight from an older one, without the list, to the new
  one: the release notes say so, and to switch automatic updates off first;
- the way back is written down, with what has to be backed up before the update.

The version is known for certain only when the release PR is open. A test
(`bridge/tests/test_addon_packaging.py`) fails there for a release with such a
section that is not listed; correct the list on `dev`, and the release PR follows.
The test does not see the release before it: check that by hand, with
`git show v<version before>:addon/config.yaml`.

### 4d. Withdrawing a release

A release that is published cannot be changed or unpublished (section 4b), and the
Supervisor offers the version that `addon/config.yaml` names on `main`. A bad release is
therefore withdrawn by a **new version that repairs it**. Note the time of each step.

1. **Decide how bad it is.** It is withdrawn when it can lose data, when it does not start,
   when something transmits that should not, or when it has a serious weakness. Anything else
   is repaired in the ordinary next release.
2. **Say so at once.** Open an issue "Do not install 1.0.0-beta.N" that says what goes wrong
   and what to do, and pin it. Put the same sentence at the top of the release's notes, which
   can still be edited. For a weakness, first open a draft advisory, and write in public only
   that the version should not be used.
3. **Tell the people who test it**, in the way they were invited. Those who have updated
   restore the backup from before
   ([going back](../quickstart.md#going-back)). The app store has no older version to offer.
4. **Repair it**: revert the change on `dev`, or correct it, and release as always. The
   version is a new and higher one. Never put `main` back to a lower one: the app's stored
   files may be of a newer kind than an older version can read.
   The checks and the approval stay as they are: a repair in a hurry needs them most.
5. **Leave the image where it is.** Whoever restores a backup has the Supervisor fetch the
   image of that version, and without it the restore fails. Keep the last three versions for
   90 days at least. Only an image that is harmful
   itself is deleted ([image publishing](image-publishing.md)).
6. **Afterwards:** close and unpin the issue, publish the advisory, and add the test that
   would have caught it.

## 5. Owner-action checklist

Done:

- [x] Create `dev` and `staging` branches off `main`.
- [x] Create the branch rulesets and the `v*` tag ruleset (§2).
- [x] Set up the promotion GitHub App and add it to the `staging` + `main`
      ruleset bypass lists; set `PROMOTE_APP_ID` / `PROMOTE_APP_PRIVATE_KEY`
      (§1a).
- [x] Create the `production` environment with its `main` / `v*`
      deployment-branch restriction (§3).
- [x] Require signed commits (all four rulesets).
- [x] Cut `v1.0.0-alpha.1` (§4a). It carries the integration zip, the bridge
      tarball, `SHA256SUMS` and both SBOMs; the provenance attestation is
      skipped while the repository is private.
- [x] Enable release immutability (§4b).

Open:

- [ ] Add the deletion-only ruleset on `dev`, `staging` and `main` with an
      empty bypass list ([repo-setup §3a](repo-setup.md)), so that no bypass
      actor and no auto-delete can remove a long-lived branch (§1b).
- [ ] Remove the required-deployment rule from the `dev` and `staging`
      rulesets, then narrow the Admin-role bypass (§2).
- [ ] Add required reviewers to `production` — available once the repository is
      public (§3).
- [ ] Add release-signing secrets to the `production` environment only, if and
      when a signing step is introduced.
- [ ] Add the repository variable `PROMOTE_APP_CLIENT_ID` (the promotion App's
      Client ID), run one promotion to confirm it, then delete the variable
      `PROMOTE_APP_ID` (§1a).
- [ ] Raise required approvals to 1 and turn on Code Owner review on `dev` and
      `staging` when a second maintainer joins.

See `SECURITY.md` for the GHAS / secret-scanning / CodeQL items that also need
owner action, and the [roadmap](../ROADMAP.md) for how they are sequenced.
