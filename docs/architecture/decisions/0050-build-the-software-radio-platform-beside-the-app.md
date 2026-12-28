---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0050. Build the software radio platform beside the app

## Context and problem statement

[0032](0032-keep-software-radio-in-a-separate-app-and-read-its-output.md) keeps
software radio out of The Cookie Jar and reads what somebody else's decoder writes.
The aim is now wider: several radios of different makes, with spectrum, audio, a
scanner and decoders in one console. No existing program does this with leases,
roles and an API that the project controls.

## Decision drivers

- The app that holds credentials and personal data gets no more hardware than it
  needs. That reason of 0032 has not changed.
- A radio needs far more processor time than text lines, and native libraries.
- It must run without Home Assistant.

## Considered options

1. **A platform of our own in this repository, in `sdr/`, with its own processes,
   images and version.**
2. The same functions inside The Cookie Jar app.
3. An existing receiver such as OpenWebRX+ beside the app, as 0032 has it for
   decoders.

## Decision outcome

Chosen option: 1. Option 2 would give the app every USB device of the host. Option 3
stays possible for anyone, but it has no capability model for ESP32 boards, no
leases between people, scanner and decoders, and no interface that the project can
keep stable.

This amends 0032: the separate part is ours. The rest of 0032 stands. The app has no
`usb` in its manifest and only reads results.

### Consequences

- Good: a fault in the radio part cannot stop the app, and the reverse.
- Good: nobody who does not want it installs any of it.
- Bad / trade-off: a second set of images, a second sign-in and a second console to
  maintain. The console shares the style sheet and the helpers of the app.
- Bad / trade-off: Home Assistant OS cannot run a Compose project. An app for it
  would need every USB device of the host and would have weaker boundaries, so it is
  a decision of its own. The owner has made it since: the platform will also run inside
  The Cookie Jar app, off by default and with one USB stick that somebody chooses. Its
  record comes with that change (PR13 of the
  [roadmap](../../sdr/DEVELOPMENT_ROADMAP.md)).
- Security impact: nothing changes in the app.

## More information

- [Architecture](../../sdr/ARCHITECTURE.md)
