---
status: accepted
date: 2026-12-27
deciders: infamousrusty
---

# 0053. Make the radio platform receive-only by construction

## Context and problem statement

Some radios that SoapySDR can open are able to transmit. The platform must not, and a
setting that switches it off could be switched on.

## Decision drivers

- Transmitting needs a licence in most bands, and a mistake reaches other people.
- A reader of the code must be able to see that it cannot happen.

## Considered options

1. **No way to express it: no operation, no capability, no binding to a library's
   transmit function, and a test that searches for them.**
2. A transmit function that is switched off.

## Decision outcome

Chosen option: 1. The list of operations is closed and a test compares it word by
word. The C functions of a library are bound one by one by name, and none that
transmits is among them. SoapyRemote's server can transmit; the platform is only
ever its client and opens receive streams only.

### Consequences

- Good: no configuration, role or request of the platform asks a radio to transmit.
- Bad / trade-off: it does not make a radio silent. The maker's code in an ESP32
  calibrates itself at the start and in the background, and that can transmit.
- Bad / trade-off: a transmitter would need a decision against this one.
- Security impact: whoever takes over the console can listen, and finds nothing there
  to send with.

## More information

- [Security and privacy](../../sdr/SECURITY.md)
