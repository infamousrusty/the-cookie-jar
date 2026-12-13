---
status: accepted
date: 2026-12-13
deciders: infamousrusty
---

# 0002. Control Biscuit nodes over the documented BLE GATT protocol

## Context and problem statement

A Biscuit is a two-MCU device (an ESP32 "WROOM" application MCU alongside the
ESP32-C5 radio). We need to drive scans and read observations from Home
Assistant without reflashing the stock firmware. Two integration surfaces were
available: the inter-MCU UART link, and the device's BLE GATT service — the
same surface the official Biscuit Manager app uses.

## Decision drivers

- Keep stock firmware intact (no reflash, no bricking risk).
- Use a surface whose framing is *confirmed*, not reverse-engineered guesswork.
- Single, well-defined trust boundary.

## Considered options

- Tap/inject on the inter-MCU UART link.
- Use the publicly documented BLE GATT integration surface.

## Decision outcome

Chosen option: "Documented BLE GATT". Control uses service UUID
`4fafc201-1fb5-459e-8fcc-c5c9c331914b` with the documented
`CMD:<command>:[param=value,...]` grammar and `DATA:`/`RSP:`/`STATUS:`/`ERROR:`
/`TIME:` responses. The client must subscribe to the Response characteristic
before writing, answer `TIME:REQUEST:` with `TIME:SYNC:<iso>:`, and respect the
single-central constraint. Full reference in `docs/biscuit-ble-protocol.md`.

### Consequences

- Good: confirmed grammar — commands and responses are tested against real
  behaviour, not inferred.
- Good: stock firmware untouched.
- Bad / trade-off: only one BLE central at a time, so the phone app and the
  bridge contend for the slot.
- Security impact: the parser treats all device output as untrusted input; the
  trust boundary is the BLE link, not the ESP-NOW mesh PSK.

## More information

- `docs/biscuit-ble-protocol.md`, `bridge/biscuit_bridge/ble_transport.py`
- Supersedes the UART-tap approach — see ADR 0003.
