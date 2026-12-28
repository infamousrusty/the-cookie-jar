---
status: accepted
date: 2026-12-14
deciders: infamousrusty
---

# 0011. Keep the biscuit_recon integration as a Bluetooth-proxy transport without a UI

## Context and problem statement

[ADR-0004](0004-proxy-node-custom-integration.md) made the `biscuit_recon`
custom integration first-class for deployments with no Bluetooth adapter on the
Home Assistant host: only Home Assistant Core's Bluetooth stack can open an
active connection through an ESPHome Bluetooth Proxy, and an add-on cannot.
[ADR-0006](0006-unified-add-on-platform.md) then made the add-on the single
runtime with the single admin UI. That leaves the integration's role to settle:
a second place to operate the system from, or something narrower.

## Considered options

- Retire the integration and require a local Bluetooth adapter.
- Keep the integration as a full peer of the add-on, with its own operator
  interface.
- Keep the integration only as the Bluetooth-proxy transport, with no operator
  interface of its own.

## Decision outcome

Chosen option: transport only. The integration stays because it is the only
way to reach a Biscuit through a Bluetooth proxy. It keeps what Home Assistant
needs from an integration: the config and options flows (pairing, region,
terms acceptance and the attack master switch for that path), its entities and
its diagnostics. It gets no panel or dashboard of its own, and no operator
workflow is added to it. The add-on's UI is the one place the platform is
operated from.

This refines ADR-0004; it does not supersede it.

### Consequences

- Good: proxy-only deployments keep working.
- Good: one admin surface to secure and review. The integration adds no web
  surface.
- Bad / trade-off: the shared pure-logic core is still vendored into the
  integration, with its sync step and drift test.
- Bad / trade-off: how the add-on's UI drives a Biscuit that is reachable only
  through the integration is not designed yet. It belongs to the control-views
  stage of the unified UI and needs its own decision there. Decided in
  [ADR-0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md).
- Security impact: the offensive-command interlocks
  ([ADR-0005](0005-attack-command-gating.md)) are enforced in the shared core,
  so they hold on the integration path as they do in the add-on.

## More information

- `custom_components/biscuit_recon/`, `scripts/sync_core.sh`
- [Unified add-on UI](../../unified-ui.md)
- Refined by
  [ADR-0034](0034-one-product-the-app-installs-its-integration.md): the integration
  is called The Cookie Jar (`the_cookie_jar`), and the app installs it; and by
  [ADR-0038](0038-the-integration-keeps-the-link.md): it connects by itself.
