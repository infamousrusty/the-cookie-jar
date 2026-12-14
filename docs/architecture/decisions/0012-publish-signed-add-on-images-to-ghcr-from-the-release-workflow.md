---
status: accepted
date: 2026-12-14
deciders: infamousrusty
---

# 0012. Publish signed add-on images to GHCR from the release workflow

## Context and problem statement

[ADR-0010](0010-add-on-distribution-private-phase.md) ships the add-on as a
bundle that the Supervisor builds on the host, and defers a registry image to
the go-public work. Home Assistant prefers pre-built images, and a publishing
pipeline that first runs on the day the project goes public is a pipeline
nobody has seen work. This record decides how images are published, which
credentials that takes, and how it can be switched on ahead of go-public
without changing how the add-on installs.

## Decision drivers

- No long-lived publishing credential where a short-lived one exists.
- The image that is published must be the image that was tested and scanned.
- A consumer must be able to prove which workflow, on which ref, produced an
  image, without trusting the registry.
- A release tag never moves to different content.
- Merging the pipeline must not change behaviour by itself, and publishing must
  not be able to block or alter a release.
- Nothing a solo maintainer has to operate or rotate by default.

## Considered options

- Keep ADR-0010 unchanged and build the pipeline at go-public.
- Use the Home Assistant builder actions as documented (one package per
  architecture, combined into a manifest by tag).
- A pipeline built from the Docker actions: one package, per-architecture
  pushes by digest, an index assembled from those digests, keyless signing.

## Decision outcome

Chosen option: the digest-based pipeline, in `release-please.yml`, after the
`artefacts` job has tagged and published the release, behind a repository
variable that is off by default.

- **Registry and name.** `ghcr.io/infamousrusty/the-cookie-jar-addon:<version>`,
  one multi-arch index for `amd64` and `aarch64`. This is the generic name Home
  Assistant now prefers; the `{arch}-` prefixed per-architecture names are a
  compatibility fallback and are not published.
- **Credentials.** GHCR is written with the workflow token (`packages: write`
  on the image jobs only). Signing is keyless. No personal access token is
  used and no secret is stored.
- **One build definition.** `.github/actions/addon-image` builds, starts, tests
  and scans the image in CI and for a release. For a release it then pushes
  that build by digest; no tag is involved until both architectures passed.
- **Index.** Assembled from the pushed digests, never from tags, and checked to
  reference exactly the manifests the run built before anything is signed. A
  version tag is written once and is not re-pointed by a re-run.
- **Evidence.** A Cosign keyless signature over the index digest, verified in
  the same job with the identity a consumer would use; BuildKit SLSA provenance
  (`mode=max`) and an SPDX SBOM per platform inside the signed index; GitHub
  artifact attestations once the repository is public.
- **Docker Hub.** An optional mirror: a separate job copies the signed index by
  digest. Its credential lives in a dedicated `dockerhub` environment and is
  never present in a job that builds or runs project code.
- **Switches.** `PUBLISH_ADDON_IMAGE=true` turns publishing on;
  `DOCKERHUB_IMAGE` turns the mirror on. Both are repository variables set by
  the owner. The owner chose on 2026-12-14 to turn publishing on during the
  private phase, with the package private and without the mirror, so that the
  path is proven before the add-on depends on it.

The Home Assistant builder actions were not used because they assemble the
manifest from per-architecture **tags** rather than digests, publish three
packages where one is enough, and leave no place between build and push for
this repository's in-image tests and scan.

ADR-0010 still describes how the add-on is installed. `addon/config.yaml` gets
no `image:` key here: while the package is private, a host could only pull it
with a stored GitHub classic token. Setting `image:` is a go-public step.
[ADR-0013](0013-install-the-add-on-from-the-published-image.md) takes that
step.

### Consequences

- Good: the publishing path is exercised on alpha releases, with no stored
  credential and no change to installation.
- Good: CI and the release share one build definition, so the release path's
  build, test and scan steps are proven on every pull request.
- Good: an image can be verified against the workflow identity on `main`, and
  the signature covers its provenance and SBOM.
- Bad / trade-off: keyless signing records the repository name, workflow path,
  ref, commit SHA and run URL in Sigstore's public transparency log,
  permanently. While the repository is private that discloses its existence
  and those identifiers. No source is recorded.
- Bad / trade-off: three more image pins that Dependabot cannot see (BuildKit,
  the SBOM scanner, and the existing QEMU image now in the shared action).
- Bad / trade-off: the image is rebuilt for the release rather than promoted
  from CI. It is tested and scanned again before it is pushed, but it is not
  byte-identical to the CI build of the same commit.
- Security impact: a registry or account compromise cannot produce an image
  that verifies. The remaining stored secret, if the mirror is enabled with a
  Docker personal access token, is account-wide by Docker's design; it is
  time-limited, environment-scoped to `main` and read by one job.

## More information

- [Image publishing](../../security/image-publishing.md): set-up, verification,
  rotation and incident steps
- `.github/actions/addon-image/action.yml`, `.github/workflows/release-please.yml`
- [ADR-0010](0010-add-on-distribution-private-phase.md),
  [ADR-0009](0009-fast-forward-promotion.md)
