# Security Policy

This repository builds a Home Assistant-controlled reconnaissance fleet around
the "Biscuit" family of devices. It includes a security-sensitive BLE/command
protocol parser and a **gated offensive-command surface**. Treat it as a
security tool and read `docs/security.md` (threat model) and
`docs/legal-compliance.md` (lawful-use rules) before use.

## Reporting a vulnerability

**Do not open a public issue for a security vulnerability.**

Report privately via GitHub's **"Report a vulnerability"** button on the
repository's **Security** tab (Private Vulnerability Reporting, which is
enabled for this repository).

Please include: affected component and version, reproduction steps, impact, and
any suggested remediation. You will receive an acknowledgement; coordinated
disclosure timelines are agreed case by case.

A confirmed exposed credential is treated as an incident: it is **revoked and
rotated**, not merely removed from the latest commit (git history retains it).

## Supported versions

The project is single-maintainer and on a pre-release (alpha) track: releases
are tagged `v1.0.0-alpha.N` and there is no stable `1.0.0` yet. Only the latest
`main` and the latest tagged pre-release are supported; there are no backported
security fixes to older revisions.

| Version | Supported |
| ------- | --------- |
| `main`  | ✅ |
| latest tagged pre-release | ✅ |
| older tagged pre-releases | ❌ — upgrade to the latest |

## Security controls in CI

Every pull request, and every push to `dev` and `main`, runs these as
independent gates. Running on the push as well as the pull request means each
commit is validated on its own SHA, which is what the promotion and release
gates check (see `docs/security/governance.md` §1a and §4):

- **Secret scanning** — Gitleaks (full git history on scheduled/`main` runs),
  alongside GitHub secret scanning with push protection on the repository.
- **Python SAST** — Bandit and Semgrep (`p/default` + `p/python`)
  (`security.yml`), and CodeQL with the `security-extended` suite on pull
  requests, pushes to `main` and a weekly schedule (`codeql.yml`).
- **Dependency, configuration and secret audit** — OSV-Scanner
  (blocking on shipped dependencies, advisory on the dev toolchain), Trivy, and
  the Dependency Review Action on every pull request, failing on a new
  dependency with a high-severity advisory (`dependency-audit.yml`).
- **Static analysis / typing** — Ruff + mypy (`ci.yml`).
- **Workflow security** — actionlint + zizmor (`quality.yml`).
- **Supply-chain posture** — OpenSSF Scorecard on every promotion to `main`
  and weekly (`scorecard.yml`); results go to code scanning and to the public
  [Scorecard viewer](https://scorecard.dev/viewer/?uri=github.com/infamousrusty/the-cookie-jar).
- **Supply chain** — all third-party Actions pinned to full-length commit SHAs;
  Dependabot proposes updates with a cooldown (`.github/dependabot.yml`).
- **Least privilege** — workflows default to `permissions: contents: read`.
- **Unit tests + coverage** — pytest with coverage gates on the
  hardware-independent bridge core and on the wardrive receiver core, plus
  property-based fuzzing of the protocol parser.
- **Distribution validation** — hassfest, HACS validation and the add-on
  linter (`home-assistant.yml`).
- **Release integrity** — releases are built from a draft, carry SHA-256
  checksums and CycloneDX + SPDX SBOMs, are tagged only after the released
  commit's required checks pass, and are immutable once published. Releases
  cut after the repository became public (after `v1.0.0-alpha.1`) also carry
  a signed build-provenance attestation.

See `docs/security/quality-gates.md` for the vulnerability-severity thresholds
that block a merge or release.

## Verifying a release

Releases from `v1.0.0-alpha.2` on are signed without long-lived keys: the
release workflow, running on `main`, signs with a short-lived Sigstore
certificate and records a GitHub build-provenance attestation. Accept only
that identity:

| | |
| --- | --- |
| Certificate identity | `https://github.com/infamousrusty/the-cookie-jar/.github/workflows/release-please.yml@refs/heads/main` |
| OIDC issuer | `https://token.actions.githubusercontent.com` |

**App image** (tested with `gh` 2.89 and needs `cosign` 3.x; no login):

```sh
IMAGE=ghcr.io/infamousrusty/the-cookie-jar-addon
VERSION=1.0.0-alpha.6   # the version you are installing
SIGNER=https://github.com/infamousrusty/the-cookie-jar/.github/workflows/release-please.yml@refs/heads/main
ISSUER=https://token.actions.githubusercontent.com

# 1. Provenance: built by the release workflow on main, on a GitHub-hosted
#    runner. Prints the verified image index digest; empty if it fails.
DIGEST="sha256:$(gh attestation verify "oci://${IMAGE}:${VERSION}" \
  --repo infamousrusty/the-cookie-jar \
  --cert-identity "${SIGNER}" --cert-oidc-issuer "${ISSUER}" \
  --source-ref refs/heads/main --deny-self-hosted-runners \
  --format json --jq '.[0].verificationResult.statement.subject[0].digest.sha256')"
echo "${DIGEST}"

# 2. Signature, over that digest (never a tag, which can be moved).
cosign verify \
  --certificate-identity "${SIGNER}" --certificate-oidc-issuer "${ISSUER}" \
  "${IMAGE}@${DIGEST}"
```

If step 1 fails, `DIGEST` is left as a bare `sha256:` and step 2 fails too.

**Release assets** (the integration zip, bridge and app bundles; same
`SIGNER` and `ISSUER`):

```sh
TAG=v1.0.0-alpha.6
gh release download "${TAG}" --repo infamousrusty/the-cookie-jar
sha256sum -c SHA256SUMS
for f in the-cookie-jar-integration-*.zip the-cookie-jar-bridge-*.tar.gz the-cookie-jar-addon-*.tar.gz; do
  gh attestation verify "${f}" --repo infamousrusty/the-cookie-jar \
    --cert-identity "${SIGNER}" --cert-oidc-issuer "${ISSUER}" \
    --source-ref refs/heads/main --deny-self-hosted-runners
  gh release verify-asset "${TAG}" "${f}" --repo infamousrusty/the-cookie-jar
done
```

A check against any other workflow, repository or branch must fail. The full
procedure, including the source commit, SBOM and in-image provenance checks,
is in [image publishing](docs/security/image-publishing.md#verifying-an-image).
Home Assistant does not verify signatures when it installs an app, so these
checks are for the operator.

## Residual risks (acknowledged)

Per §2.1 of the engineering standard, controls that cannot be fully satisfied
in the current setup are recorded here rather than left implicit:

- **Single maintainer** — independent human review is not always available.
  CODEOWNERS and required status checks still force a review step and
  conversation resolution, but a second reviewer should be added when possible.
- **History from the private phase** — the repository was developed in private
  until 14 December 2026. CodeQL, Dependency Review, GitHub secret scanning
  and build provenance only became available at that point, so
  `v1.0.0-alpha.1` was released without them (it was gated by Gitleaks,
  Bandit, Semgrep, OSV-Scanner and Trivy) and carries no provenance
  attestation.
- **Ruleset bypass** — the repository Admin role is a bypass actor on every
  branch and tag ruleset, so the maintainer (and anything acting with the
  maintainer's credentials) can push past the required checks. This is what
  lets a sole maintainer merge at all under the current rules; it is recorded
  in `docs/security/governance.md` §2 and is to be narrowed, not left
  indefinitely. The bypass covers the force-push and deletion rules too: a
  merged promotion PR once put a stray commit on `main` and auto-deleted
  `staging` (recovered before any release; governance §1b). Deletion is now
  closed off separately: a `restrict-deletion` ruleset with no bypass actors
  covers `dev`, `staging` and `main`.
- **Release approval is not independent** — the `production` environment
  restricts deployments to `main` and `v*` and holds each release for a
  required reviewer. That reviewer is the sole maintainer, so the approval is
  a deliberate pause, not a second pair of eyes.
- **Legacy web UI without a Content-Security-Policy** — the original add-on
  page (`webui.py`) is still served at the ingress root until the unified UI
  replaces it; the new surface under `/app/` enforces a strict CSP
  (`docs/unified-ui.md`).
- **Web UI has no login of its own** — Home Assistant ingress authenticates the
  user. In the add-on the UI binds all interfaces (ingress reaches it over the
  container network), publishes no host port and refuses every peer except the
  Supervisor's ingress gateway, so another add-on on the same host cannot use
  it. Standalone, it listens on loopback and will not start on a network
  interface without an allow-list (`bridge/biscuit_bridge/access.py`). A
  standalone operator who exposes it must put an authenticating proxy in front.
  Requests that change state must also carry a custom header and must not be
  cross-site, so a page on another site cannot act through a signed-in browser.
- **The admin UI can issue upload credentials** — anyone who can use the admin
  UI can register, rotate and revoke the nodes allowed to upload to the
  receiver. That is the same trust as the rest of the UI (it can already send
  device commands), and a node token grants uploading only. The receiver's
  administration socket has no authentication of its own: it is a Unix socket
  readable by the add-on's user alone, and the UI reaches a fixed set of
  operations on it (`docs/unified-ui.md`).
- **The upload receiver is a network listener outside ingress** — it is off by
  default, serves HTTPS only and authenticates every upload with a per-node
  bearer token, and the add-on publishes its port only when the operator
  assigns a host port. Once published it is reachable by whoever can reach
  that port: it has no cap on simultaneous connections, so an internet-facing
  deployment needs a reverse proxy in front (`addon/README.md`).
- **Vendor firmware is untrusted** — `firmware/c5-eval/` holds vendor artefacts,
  not our source, and is excluded from scanning.

## Hardening checklist (requires repository-owner action)

The full branch-protection, environment and release-flow specification is in
[docs/security/governance.md](docs/security/governance.md). Summary of what the
owner must configure (cannot be set from a pull request):

- [x] **Branch rulesets** on `dev`, `staging` and `main`, and a tag ruleset on
      `v*`: pull requests required (squash only), required status checks
      (strict), stale approvals dismissed, conversation resolution, signed
      commits, force-pushes and deletion blocked; Code Owner review required on
      `main`. See governance §2 for the bypass actors.
- [x] **`production` deployment environment**, restricted to `main` and `v*`,
      created before the first release.
- [x] **Deletion-only ruleset** with no bypass actors on `dev`, `staging` and
      `main`.
- [x] **Release immutability** enabled.
- [x] **Private vulnerability reporting** (Settings → Code security).
- [x] **Secret scanning + push protection**.
- [x] **CodeQL / code scanning** — runs from `codeql.yml` (advanced setup).
- [x] **Environment required reviewers** on `production` (the maintainer; one
      approval per release, first used for `v1.0.0-alpha.2`).
- [ ] **GitHub Pages** — enable if the docs site is to be published
      (`docs.yml` builds it as an artefact until then).
- [x] **HACS listing prerequisites** — the repository is public and has a
      description, topics and a published release, and the integration ships
      its brand images in `custom_components/biscuit_recon/brand/` (the HACS
      `brands` check runs in CI).

The unticked items are sequenced in the [roadmap](docs/ROADMAP.md) under the
go-public entry.
