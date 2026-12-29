---
status: accepted
date: 2026-12-29
deciders: infamousrusty
---

# 0086. Release the gateway with the app

## Context and problem statement

The gateway ([ADR-0081](0081-a-separate-debian-gateway-for-remote-devices.md)) had a version
of its own, and its image was only to be had from a run of a workflow, for two weeks and with
a GitHub account. How does somebody get a gateway that fits their app?

## Decision drivers

- App and gateway speak one protocol. Nobody should have to look up which two fit.
- What is installed as a whole operating system has to be what was tested, and it has to be
  possible to check where it came from.
- One maintainer: no second release to make, and no key to look after without need.

## Considered options

- A: a version and a release of its own for the gateway
- B: one version for app and gateway, and the image in the app's release
- C: a signed package archive for the gateway's packages

## Decision outcome

Chosen option: "B".

- **One version.** The release stamps it into the image, the four packages and the radio's
  programs. Debian's form of `1.0.0-alpha.11` is `1.0.0~alpha.11`.
- **One file**, `cookie-jar-gateway_<version>.tar`, with the image, the packages, the script
  that writes the image, and the example of the set-up file. It is in the release's
  `SHA256SUMS` and has a build attestation like the other files.
- **Tested before it is published.** The release builds the image, starts it in a virtual
  machine with Secure Boot, and publishes that same file. If a test fails, the release stays
  a draft, because a published one takes no more files.
- **An update is the packages of the same file**, installed over SSH. The gateway stays joined.

C is still wanted, because only it lets the gateway's packages update themselves. It needs a
signing key and a place that is always there, and does not replace the image.

### Consequences

- Good: the version that the app shows is the version of the gateway to get.
- Good: a fault in the image shows before a release, not after it.
- Bad / trade-off: a release takes a quarter of an hour longer, and a fault in the gateway
  holds up the app as well.
- Bad / trade-off: a gateway's packages change version with each release, also when nothing
  in them changed.
- Security impact: people install an image that was built on GitHub's machines from Debian's
  packages of that day. The manifest in the file names each with its version.

## More information

- [Gateway for remote devices](../../gateway/README.md)
- [Governance, section 4](../../security/governance.md)
