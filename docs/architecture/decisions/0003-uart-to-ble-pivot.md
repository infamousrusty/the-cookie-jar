---
status: accepted
date: 2026-12-13
deciders: infamousrusty
---

# 0003. Pivot from a passive UART tap to BLE GATT control

## Context and problem statement

The initial design treated the bridge as a **passive tap** on the Biscuit's
inter-MCU UART link: it read the text records the WROOM already emits and did
not inject anything, because the exact command *write* framing was not confirmed
on hardware. This gave observability but no reliable control, and injecting
guessed UART frames risked undefined device behaviour.

## Considered options

- Keep guessing/confirming the UART command framing on hardware.
- Switch control to the confirmed BLE GATT surface (ADR 0002), keeping the UART
  path only as an optional passive tap.

## Decision outcome

Chosen option: "Switch control to BLE GATT". The confirmed BLE grammar removed
the need to guess UART write framing. The UART reader is retained as an
*optional, passive* transport (`transport=uart`) for observation only; it never
injects command frames by default.

### Consequences

- Good: control is now based on a confirmed protocol rather than unverified
  framing — no speculative writes onto the inter-MCU bus.
- Good: observability via UART is still available where wanted.
- Bad / trade-off: two transports to maintain; the UART path is lightly used and
  carries the lower test coverage of the I/O layers.
- Security impact: eliminates the risk of injecting malformed frames onto an
  unauthenticated internal bus.

## More information

- `bridge/biscuit_bridge/uart_reader.py`, `bridge/biscuit_bridge/commands.py`
- Builds on ADR 0002.
