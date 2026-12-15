---
status: accepted
date: 2026-12-15
deciders: infamousrusty
---

# 0015. Passive scan buttons on the biscuit_recon device

## Context and problem statement

[ADR-0011](0011-integration-as-proxy-transport.md) kept the `biscuit_recon`
integration as a Bluetooth-proxy transport with no operator interface of its
own, and noted that how the add-on's UI drives a Biscuit reachable only
through the integration was not designed yet. The first claim on real
hardware (a DIY ESP32-C5 Biscuit through an ESPHome proxy, 2026-12-15) showed
what that leaves a proxy-only deployment with: a connected, idle device whose
page offers no way to start a scan. A Biscuit reports nothing until it is told
to, so every sensor stays empty, and the only control is the `run_command`
action in Developer tools.

## Decision drivers

- A proxy-only deployment must be usable on its own. It is a first-class path
  ([ADR-0004](0004-proxy-node-custom-integration.md)).
- One admin surface to secure: no second web surface, no second place to run
  the catalogue from.
- The offensive-command interlocks ([ADR-0005](0005-attack-command-gating.md))
  must not gain a way round them.

## Considered options

- Keep actions only until the add-on's control views exist.
- Add button entities for passive scans and stop to the device.
- Add a select or a panel that exposes the whole catalogue.

## Decision outcome

Chosen option: "button entities for passive scans and stop", decided by the
owner on 2026-12-15. The device gets three buttons: start a Bluetooth scan
(`sniffbt_all`), start a Wi-Fi scan (`scan_all`), and stop. Buttons are
entities, which ADR-0011 already keeps, and they add no web surface.

This refines ADR-0011; it does not supersede it. The integration still has no
panel or dashboard, and the add-on's UI remains the place the platform is
operated from once its control views exist.

The buttons are bounded in two independent ways:

1. Only a passive command may be offered: not an attack, not audited, no
   credential or handshake capture, nothing that transmits or probes, nothing
   that needs arguments. A button whose command is missing from the catalogue,
   or has stopped being passive, is not created.
2. A press goes through the same function as the action, with gated commands
   switched off for that call: the master switch and the terms acceptance are
   treated as off, so the shared core refuses and audits any gated key
   whatever the device's options say.

Everything else in the catalogue stays on the `run_command` action.

### Consequences

- Good: a proxy-only deployment can be operated from the device page.
- Good: the action and the buttons share one code path, so a failure to reach
  the Biscuit is reported the same way from both, with its reason.
- Bad / trade-off: a third entity platform to maintain, and three fixed
  commands chosen for the user. Any other scan is still an action call.
- Bad / trade-off: the open question in ADR-0011 stays open. These buttons do
  not let the add-on's UI drive a proxy-only Biscuit.
- Security impact: none of the three commands transmits or is gated. A press
  needs the same Home Assistant authorisation as any entity service call. The
  interlocks are unchanged for the action and cannot be reached from a button.

## More information

- `custom_components/biscuit_recon/button.py`, `async_run_command` in
  `custom_components/biscuit_recon/__init__.py`
- `tests/ha_integration/test_buttons.py`
