---
status: accepted
date: 2026-12-14
deciders: infamousrusty
---

# 0006. Run the platform as one Home Assistant add-on

## Context and problem statement

The system has two halves that handle the same class of personal data (MAC
addresses, SSIDs, positions). Biscuit control lives in this repository as a
bridge with an add-on wrapper and a custom integration. Wardrive capture and
indexing lived in a sibling repository as a Home Assistant custom integration
that accepted node uploads over a bearer-token HTTP endpoint and parsed and
indexed them inside Home Assistant Core. A security review of that integration
found that upload parsing ran on Core's event loop, so one node could stall the
whole Home Assistant instance, and that its CI, release and supply-chain
controls were well behind this repository's.

The owner's goal is one platform: one settings area, one navigation, one admin
UI and one engineering standard across both halves.

## Decision drivers

- Untrusted input (node uploads, radio observations) must not be processed
  inside Home Assistant Core.
- One CI, release and supply-chain pipeline, not two to keep in step.
- One operator surface, authenticated by Home Assistant.
- Least privilege for the component that handles untrusted data.

## Considered options

- Keep two repositories and two deliverables, aligned by a shared standard.
- Fold the wardrive code into the `biscuit_recon` custom integration, running
  in Home Assistant Core.
- One add-on that hosts both halves, with the wardrive code imported into this
  repository.

## Decision outcome

Chosen option: one add-on. The wardrive receiver is imported into this
repository (`receiver/`, pure-logic core first) and re-platformed onto the
add-on runtime alongside the bridge. The add-on is the single runtime and hosts
the single admin UI. Its name is **The Cookie Jar** and its slug is
`the_cookie_jar`, renamed from `biscuit_bridge` before any release shipped the
add-on, because the Supervisor keys an add-on's `/data` by its slug.

The sibling repository's own test and release workflows are dropped in favour
of this repository's pipeline.

### Consequences

- Good: parsing and indexing run in the add-on's own process and container. A
  malformed or hostile upload can exhaust the add-on, not Home Assistant.
- Good: one image to build, test and scan; one release; one set of gates.
- Good: Home Assistant ingress authenticates the operator, so the admin UI
  carries no login of its own.
- Bad / trade-off: add-ons need Home Assistant OS or a Supervised install. Home
  Assistant Container and Core installs cannot run the platform.
- Bad / trade-off: the receiver's Home Assistant adapter layer has to be
  rewritten for the add-on runtime; only the pure-logic core carries over
  unchanged.
- Bad / trade-off: a Bluetooth-proxy deployment still needs the custom
  integration ([ADR-0011](0011-integration-as-proxy-transport.md)), so the
  platform is one add-on plus one thin integration, not literally one artefact.
- Security impact: the add-on runs as root inside its container, as Home
  Assistant add-ons do, constrained by its manifest (no `privileged`, no
  `full_access`, no host network, read-only `/ssl`) and AppArmor. That standing
  waiver is recorded in [quality gates](../../security/quality-gates.md).

## More information

- `addon/`, `bridge/biscuit_bridge/`, `receiver/wardrive_receiver/`
- [Unified add-on UI](../../unified-ui.md), [roadmap](../../ROADMAP.md)
- [ADR-0007](0007-separate-ingest-boundary.md) (ingest boundary),
  [ADR-0008](0008-web-component-admin-ui.md) (frontend),
  [ADR-0010](0010-add-on-distribution-private-phase.md) (distribution)
