---
status: proposed
date: 2026-12-25
deciders: infamousrusty
---

# 0030. Reach boards through a Bluetooth gateway firmware of our own

## Context and problem statement

The board designs assume a serial cable to the host. Many Home Assistant
installations have no free port, or run where none can be passed through. The
owner decided on 2026-12-25 that the route most people can use comes first, and
that is a Bluetooth proxy. Few boards offer their data over Bluetooth, and those
that do ask for no key and accept every command.

## Decision drivers

- Usable without a port on the host and without Wi-Fi where the board is.
- What was heard is personal data: unreadable to the proxy, to Home Assistant and
  to anyone nearby.
- One decoder for each board, whatever the route.
- No route by which the app can make a board attack.

## Considered options

1. **An own ESP32 firmware with its own service, relaying lines.**
2. An own firmware that imitates a Biscuit.
3. ESPHome's serial proxy only.
4. The Bluetooth bridges that GhostESP and Bruce have.

## Decision outcome

Chosen option: 1, because it is the only one that works through a Bluetooth proxy
and meets the security drivers. Option 3 is supported as well: it costs one small
transport and no firmware, but needs Wi-Fi and is marked experimental upstream.
Option 2 would record a false origin and inherit a link without encryption of its
own. Option 4 fails the security drivers and covers two firmwares.

The gateway:

- has a built-in passive scan, so that one ESP32 is enough, and later a cable
  input for other boards;
- passes lines and does not decode;
- seals them for the app with the Noise pattern that ESPHome also uses. The
  `biscuit_recon` integration relays sealed messages and holds no key;
- lets through only the passive commands of the selected board's profile;
- sends numbered batches until they are confirmed, so that a lost connection
  neither loses nor doubles records.

### Consequences

- Good: works on every installation with one proxy or adapter that can open
  connections.
- Good: the planned 802.15.4 firmware becomes one input of this one.
- Bad / trade-off: the project maintains a firmware and its toolchain.
- Bad / trade-off: listen-only proxies (Shelly, SMLIGHT) carry only a summary.
- Bad / trade-off: the speed of the link is unknown and is measured before
  anything else is built.
- Security impact: a new radio-facing listener, which answers only to a holder of
  the key. Two new libraries in the app.

## More information

- Design: [Bluetooth gateway](../../ingest/bluetooth-gateway.md),
  [device lines](../../ingest/device-lines.md)
- Builds on [0011](0011-integration-as-proxy-transport.md),
  [0016](0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md),
  [0021](0021-adapter-architecture-and-offensive-policy.md) and
  [0026](0026-transport-abstraction-and-session-supervision.md)
