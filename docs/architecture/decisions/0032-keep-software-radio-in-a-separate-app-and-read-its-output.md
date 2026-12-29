---
status: superseded
date: 2026-12-25
deciders: infamousrusty
---

# 0032. Keep software radio in a separate app and read its output

## Context and problem statement

An SDR stick adds aircraft and sub-GHz sensors. On Home Assistant an app gets USB
through `usb: true`, which opens every USB device of the host to it.

## Decision drivers

- The app that holds credentials and personal data gets no more hardware than it
  needs.
- Decoders are C programs that read whatever is on the air.
- Working decoders exist.

## Considered options

1. **A separate decoder app; The Cookie Jar reads its output.**
2. The decoders inside The Cookie Jar, with `usb: true`.
3. The same, with a single USB device chosen as an option.

## Decision outcome

Chosen option: 1. Option 2 breaks the first driver. Option 3 is narrower, but a
USB device has no lasting name, so the choice can point to nothing or to another
device after a restart.

rtl_433 is used from an existing app. For aircraft an existing app serves a first
test, and a small one of our own follows if that proves useful.

### Consequences

- Good: a fault in a decoder stays in the decoder's app.
- Good: any decoder that writes the same format can be used.
- Bad / trade-off: the operator installs a second app, written by others.
- Security impact: the feed is untrusted input with limits on size, time and
  address. Tyre sensor ids are left out by default and never kept unhashed.

## More information

- Design: [SDR](../../ingest/sdr.md)
- Builds on [0006](0006-unified-add-on-platform.md) and
  [0023](0023-live-observation-data-model.md)
- Amended by [0050](0050-build-the-software-radio-platform-beside-the-app.md): the
  separate part is a platform of the project's own
- Superseded by [0060](0060-put-the-radio-into-the-app-with-one-usb-stick.md): the radio is
  in the app, which may open one USB device. A stick does have a lasting name, its socket
