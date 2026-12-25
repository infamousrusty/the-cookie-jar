# Quality gates and vulnerability thresholds

Measurable acceptance criteria for changes and releases (§10 of the engineering
standard). These are the policy; the CI workflows are the enforcement.

## Finding → action

| Finding | Default action |
| --- | --- |
| Critical vulnerability | **Block** merge/release |
| High vulnerability | **Block** unless formally risk-accepted (see exceptions) |
| Medium vulnerability | Remediate, or document an approved, expiring exception |
| Low vulnerability | Track and remediate according to risk |
| Exposed secret | **Block immediately**; revoke and rotate |
| Failed unit test | **Block** |
| Failed required build / validation | **Block** |
| Formatting / lint failure | **Block** |
| Required static-analysis failure (Ruff, mypy, Bandit) | **Block** |
| Workflow security finding (actionlint, zizmor) | **Block** |
| Workflow `run:` block that does not parse (`bash -n`), or shellcheck missing for actionlint | **Block** |
| Distribution-validation failure (hassfest/HACS/add-on) | **Block** |
| Add-on image does not build, fails its in-image tests or its start against a broker, or carries a fixable HIGH/CRITICAL vulnerability (either architecture) | **Block** (takes effect once the two `Add-on image` jobs are in the required checks; see [repo setup §3c](repo-setup.md)) |
| Unapproved licence (dependency) | **Block** release |
| Missing required provenance | **Block** release (once release automation lands) |

## Coverage

- Measured on the hardware-independent core; see
  [testing](../testing.md#coverage-policy).
- Track overall line coverage, branch coverage, new/changed-code coverage,
  critical-component coverage and regression coverage.
- Coverage must not rise by adding meaningless assertions.

## Security exceptions

An exception to any **block** above must be recorded (an issue labelled
`security-exception`) with:

- finding identifier and affected component;
- risk assessment and justification;
- compensating controls;
- responsible owner;
- **expiry date** and remediation plan.

Exceptions are time-limited and must never silently become permanent
exclusions. The scheduled scans surface exceptions approaching expiry.

### Standing architectural waivers

Distinct from the time-limited exceptions above, a small number of findings are
permanent because they reflect a platform constraint, not deferred work. These
are scoped as narrowly as the tool allows, carry an in-file justification, and
are re-reviewed whenever the affected component changes:

| Finding | Scope | Why it stands | Where |
| --- | --- | --- | --- |
| Container runs as root (`missing-user` / `AVD-DS-0002`) | `addon/Dockerfile` only | Home Assistant add-ons run as root by design: the Supervisor owns `/data` and the s6 init starts as root. Privilege is constrained by the add-on's `config.yaml` (no `privileged`/`full_access`, `host_dbus` only) and its own AppArmor profile (`addon/apparmor.txt`, which also closes the mapped Home Assistant configuration folder to everything but the integration's installer), not by a Dockerfile `USER` (which would break `/data` writes and BlueZ/D-Bus access). The standalone bridge image (`bridge/Dockerfile`) runs as a non-root uid and is **not** waived. | Semgrep: inline `# nosemgrep` in `addon/Dockerfile`. Trivy: path-scoped `.trivyignore.yaml`. |

The add-on image also carries one inline Hadolint waiver, for the same kind of
reason:

| Finding | Scope | Why it stands | Where |
| --- | --- | --- | --- |
| `apk upgrade` in a Dockerfile (`DL3017`) | One `RUN` in `addon/Dockerfile` | The base image is pinned by digest and is a monthly snapshot. Without the upgrade the image ships whatever Alpine security fixes were published after the snapshot (the first image scan found fixable HIGH findings in OpenSSL, BusyBox, libxml2 and SQLite). The image is built on the user's host at install time, so patched packages matter more than a byte-identical rebuild. The `Add-on image` jobs rebuild, test and scan the result on every pull request and weekly. | Inline `# hadolint ignore=DL3017` with the justification above it. |

One zizmor finding is waived inline, and is meant to be removed rather than to
stand:

| Finding | Scope | Why | Revisit |
| --- | --- | --- | --- |
| `self-repository` (use `$/…` instead of `./…` for an action in this repository) | The two `uses: ./.github/actions/addon-image` steps, in `home-assistant.yml` and `release-please.yml` | actionlint, the other half of the required Actions gate, rejects the `$/` form (1.7.12), and with `./` it also type-checks the step's inputs against the action. Both steps run straight after a checkout with `persist-credentials: false` and nothing writes to the workspace in between. In the release workflow `./` is also the intended meaning: the release is built by the released commit's own build definition. | When actionlint parses `$/`: switch `home-assistant.yml`, and decide the release workflow on its merits. |

### Dependency-scan risk tiering (OSV-Scanner)

Dependency vulnerability scanning is split by what actually reaches a deployed
node:

- **Shipped dependencies — blocking.** The app image's lock
  (`addon/requirements.txt`: the exact version of every package, direct or
  not, that the bridge and the receiver run on) gates the build on any known
  vulnerability. This is what runs on a user's Home Assistant instance. The
  two range files the lock is compiled from (`bridge/requirements.txt`,
  `receiver/requirements.txt`) are not scanned: a range names no version, so
  OSV-Scanner filters each entry as unscannable and reports nothing, which is
  what this gate did until the lock existed.
- **Dev / CI toolchain — advisory (non-blocking).** `requirements-dev.txt` and
  `requirements-docs.txt` are scanned and reported, but do not block, because
  their findings are speculative transitive resolutions of pinned tools
  (Semgrep, MkDocs) that never execute in production and are kept current by
  weekly Dependabot (now with a 7-day cooldown). Toolchain findings are still
  visible in the job log and triaged; they are not silently dropped.

If GitHub Advanced Security is enabled (or the repo made public), the
Dependency Review Action adds a third, PR-diff gate on top of this.

> **Why the OSV-Scanner CLI, not the two marketplace OSV actions.** Upstream
> OSV-Scanner ships two reusable workflows — `osv-scanner-reusable.yml` (full
> scan, on push/schedule/release) and `osv-scanner-reusable-pr.yml`
> (PR-differential). We use **neither**; we run the pinned OSV-Scanner **CLI
> binary** (digest-verified) in the `osv-scanner` job of `dependency-audit.yml`.
> That one job already provides both trigger modes the pair would give you — it
> runs on `pull_request`, weekly `schedule`, and `push` to `main` — and adds two
> things the stock workflows do not: a **digest-pinned** binary (not just a
> ref-pinned action) and **risk tiering** (blocking on shipped deps, advisory on
> the toolchain). The stock workflows also upload SARIF via
> `github/codeql-action/upload-sarif`, which needs **code scanning (GHAS on a
> private repo)** and so would not work here anyway. **Do not enable the two
> marketplace OSV actions** — they would duplicate coverage, add an extra
> supply-chain dependency to pin, and partly no-op on this private repo. Because
> OSV runs as a CLI download (`curl`), it is **not** a `uses:` action and needs
> **no entry in the Actions allow-list** (§1b of the setup walkthrough).

## Current status against the standard

| Control | State |
| --- | --- |
| Secret scanning (Gitleaks) | ✅ active |
| Python SAST (Bandit) | ✅ active |
| Lint/format/type (Ruff, mypy) | ✅ active |
| Workflow security (actionlint, zizmor) | ✅ active |
| Workflow shell syntax (`bash -n` over every `run:` block; actionlint fails closed without shellcheck) | ✅ active |
| Dependency update automation (Dependabot) | ✅ active |
| Unit tests + coverage gate | ✅ active |
| HA distribution validation | ✅ active |
| Semgrep SAST | ✅ active |
| OSV-Scanner / Trivy dependency, config & secret audit | ✅ active |
| Parser fuzzing (Hypothesis, in CI) | ✅ active |
| Deeper fuzzing (Atheris harness) | ✅ scaffolded (run locally / isolated runner) |
| SBOM (CycloneDX + SPDX) + SHA256 checksums | ✅ in release pipeline |
| SLSA build provenance attestation | ⏳ gated — activates when public (see note) |
| Add-on image: push by digest, keyless signature verified in the pipeline, BuildKit provenance + SBOM in the signed index | ✅ in release pipeline; a release whose manifest names the image is held as a draft unless `PUBLISH_ADDON_IMAGE` is `true` ([image publishing](image-publishing.md)) |
| CodeQL / code-scanning SARIF | ⏳ gated — activates when public / GHAS on |
| Dependency Review Action | ⏳ gated — activates when public / GHAS on |

> **Build provenance is gated on repository visibility.** GitHub artifact
> attestations (`actions/attest-build-provenance`) are **not available for
> user-owned private repositories** — the attestation API returns *"Feature not
> available for user-owned private repositories"* and fails the step. So the
> provenance step in `release-please.yml` is gated with
> `if: ${{ !github.event.repository.private }}`, the same visibility gate used
> for CodeQL and the Dependency Review Action. This is a **private-phase
> residual**, not a design gap: every release still ships both SBOMs
> (CycloneDX + SPDX) and SHA256 checksums, and the SLSA provenance attestation
> returns automatically once the repo goes public (or moves to an org on a plan
> that supports private-repo attestations). The job's `id-token: write` and
> `attestations: write` permissions are retained for that transition.

See `SECURITY.md` for the owner-action hardening checklist.
