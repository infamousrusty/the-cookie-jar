---
status: superseded
date: 2026-12-14
deciders: infamousrusty
---

# 0010. Distribute the add-on as a locally built bundle during the private phase

> Superseded by [ADR-0013](0013-install-the-add-on-from-the-published-image.md)
> on 2026-12-14, when the repository became public.

## Context and problem statement

A Home Assistant add-on reaches a host in one of two ways. Either the
Supervisor pulls a pre-built image from a registry, or it builds the image on
the host from the add-on's folder. Home Assistant's developer guidance prefers
pre-built images and describes local builds as suited to early-stage projects.
This repository is private, and until this decision nothing built the add-on
image at all: the first CI build showed it could not be built or started by a
current Supervisor.

## Decision drivers

- The image must be proven to build, start and scan clean on every supported
  architecture before anyone installs it.
- While the repository is private, an image in its registry would be private
  too, and every host would need registry credentials to pull it.
- Build provenance attestation is not available to a user-owned private
  repository, so a published image could not carry provenance yet.
- No infrastructure that a solo maintainer has to operate.

## Considered options

- Publish multi-architecture images to a registry now.
- Ship the add-on folder and let the Supervisor build it, with CI building,
  testing and scanning the same inputs.
- Both.

## Decision outcome

Chosen option: no registry during the private phase. Each release carries an
add-on bundle (`the-cookie-jar-addon-<version>.tar.gz`, reproducible, listed in
`SHA256SUMS`) that the Supervisor builds on the host. CI builds the image for
`amd64` and `aarch64` on every pull request and weekly, runs the bridge tests
on the image's interpreter, starts it against a real broker and scans it.
Nothing is pushed.

Publishing a signed, attested image to a registry is part of the go-public
work, at which point this decision is revisited.

### Consequences

- Good: no registry credentials on hosts, no registry to secure, and no
  published artefact without provenance.
- Good: the Dockerfile, the launcher and the pinned base are exercised on both
  architectures before a release exists.
- Bad / trade-off: the image a host runs is built on that host. It comes from
  the inputs CI tested, but it is not the same bytes CI scanned: Alpine
  packages are upgraded at build time and Python dependencies resolve within
  version ranges until the runtime lock file lands.
- Bad / trade-off: the first build needs outbound access to `ghcr.io` and
  `pypi.org`, and takes minutes on a small host.
- Bad / trade-off: this departs from Home Assistant's stated preference, and
  updates are manual (replace the folder, rebuild) rather than offered by the
  Supervisor from a repository.
- Security impact: the base image is pinned by tag and digest, dependencies
  install from wheels only, and the bundle's checksum is published with the
  release. The integrity of the built image rests on those inputs and on the
  host's network path to the registries during the build.

## More information

- `addon/README.md`, `scripts/stage_addon.sh`, `scripts/addon_smoke.sh`
- `.github/workflows/home-assistant.yml` (job `Add-on image`)
- [Roadmap](../../ROADMAP.md): runtime dependency lock; the go-public bundle
- [ADR-0006](0006-unified-add-on-platform.md)
