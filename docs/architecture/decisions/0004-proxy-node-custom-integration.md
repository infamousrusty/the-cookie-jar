---
status: accepted
date: 2026-12-13
deciders: infamousrusty
---

# 0004. Deliver proxy-node control as a Home Assistant custom integration

## Context and problem statement

A requirement is that Biscuits must be reachable through ESPHome **Bluetooth
Proxy** nodes with **no Bluetooth adapter on the Home Assistant host**. Active
BLE connections over a proxy are established by Home Assistant Core's Bluetooth
stack, not by an add-on container — an add-on can only use a *local* adapter.

## Considered options

- Home Assistant add-on using a local Bluetooth adapter (the bridge container).
- A Home Assistant **custom integration** that uses Core's proxy-capable
  Bluetooth stack (active connections via `bluetooth`/`bleak-retry-connector`).

## Decision outcome

Chosen option: both, for different deployments. The **custom integration**
(`custom_components/biscuit_recon/`) is first-class for the proxy-only case: it
runs inside HA Core and so can open active connections through ESPHome Bluetooth
Proxy nodes without any host adapter. The **add-on** (`addon/`) remains for
deployments that do have a local adapter. The pure-logic core is shared
byte-identically between the two via `scripts/sync_core.sh`.

### Consequences

- Good: proxy-only deployments work with zero host Bluetooth hardware.
- Good: one source of truth for parser/catalogue/commands/identity.
- Bad / trade-off: the core is vendored into the integration (HACS requires
  self-contained integrations), needing a sync step and a drift test.
- Security impact: credentials and trust stay with each component; the
  integration does not inherit trust from the stock device firmware.

## More information

- `custom_components/biscuit_recon/`, `docs/architecture.md`
- Manifest declares `bluetooth_adapters` dependency and `bleak-retry-connector`.
- Refined by
  [ADR-0034](0034-one-product-the-app-installs-its-integration.md): the two are one
  product. The integration is called The Cookie Jar (`the_cookie_jar`), and the app
  installs it.
