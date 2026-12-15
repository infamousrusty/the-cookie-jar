---
status: accepted
date: 2026-12-14
deciders: infamousrusty
---

# 0013. Install the add-on from the published image

## Context and problem statement

[ADR-0010](0010-add-on-distribution-private-phase.md) had the Supervisor build
the add-on on each host from a release bundle, because the repository was
private and a registry image would have needed credentials on every host. It
said the decision would be revisited at go-public. The repository became public
on 2026-12-14, and [ADR-0012](0012-publish-signed-add-on-images-to-ghcr-from-the-release-workflow.md)
already publishes a signed multi-architecture image to GHCR with each release.
What remains is how a host gets the add-on.

## Decision drivers

- Home Assistant's guidance prefers pre-built registry images over builds on
  the host.
- A host should run the bytes that CI built, tested and scanned, not a rebuild
  that resolves packages again.
- Updates should be offered by the Supervisor, not done by replacing a folder.
- A release that cannot be installed must not be published: releases are
  immutable.
- A build-from-source path should remain for anyone who will not trust a
  registry image.

## Considered options

- Keep the bundle as the only install path.
- Point the manifest at the published image and make the repository an app
  repository; keep the bundle as a build-from-source alternative.
- Point the manifest at the image and stop shipping the bundle.

## Decision outcome

Chosen option: the published image is the default, and the bundle stays as the
build-from-source path.

- `repository.yaml` at the repository root makes the repository's URL an app
  repository the Supervisor can add.
- `addon/config.yaml` declares
  `image: ghcr.io/infamousrusty/the-cookie-jar-addon`, one multi-architecture
  name. The Supervisor pulls `<image>:<version>`.
- The release bundle's manifest has the `image:` key removed
  (`scripts/stage_addon.sh --bundle`), so a bundle install still builds on the
  host from the bundled Dockerfile.
- The release workflow refuses to tag and publish a release whose manifest
  declares an image the workflow would not push: the name must match, and the
  repository variable `PUBLISH_ADDON_IMAGE` must be `true`. The check runs
  while the release is still a draft.

The GHCR package must be public before this reaches `main`, and it is: a
package created by a workflow with the workflow token takes the visibility of
its repository, so the first publish (`1.0.0-alpha.2`) created it public. That
cannot be undone.

### Consequences

- Good: a host runs the image CI built, tested and scanned, identified by a
  digest that the signature and provenance cover.
- Good: installs take seconds, need no build on the host, and updates arrive
  through the Supervisor.
- Good: turning publishing off can no longer produce a release nobody can
  install. It holds the release as a draft instead.
- Bad / trade-off: the Supervisor reads the manifest from `main`, and the image
  for a new version is pushed by the release workflow after the release is
  published. For that interval (the release job's wait for checks, then an
  emulated arm64 build: tens of minutes) an update or a fresh install fails on
  the pull and succeeds when retried.
- Bad / trade-off: a failed image job after the release is published leaves a
  release whose image is missing until **Re-run failed jobs** completes.
- Bad / trade-off: installs now depend on GHCR being reachable and on the
  package staying public.
- Security impact: the Supervisor does not verify signatures. The signature and
  attestations are for the maintainer and for anyone deciding whether to trust
  an image ([image publishing](../../security/image-publishing.md)). What a
  host trusts is the registry, the package's write access (the release
  workflow's token only) and the manifest on `main`.

## More information

- Supersedes [ADR-0010](0010-add-on-distribution-private-phase.md).
- `repository.yaml`, `addon/config.yaml`, `addon/README.md`,
  `scripts/stage_addon.sh`, `.github/workflows/release-please.yml`
  (`Check the add-on's image will be published`).
- Home Assistant developer documentation: app configuration (`image`), app
  repositories (`repository.yaml`).
