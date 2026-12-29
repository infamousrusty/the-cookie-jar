---
status: proposed
date: 2026-12-28
deciders: infamousrusty
---

# 0085. Work out a radio's samples on the gateway

## Context and problem statement

An RTL-SDR stick on the gateway ([ADR-0081](0081-a-separate-debian-gateway-for-remote-devices.md))
sends two bytes for each sample, two million times a second. The app needs what is in them:
spectra, sound, levels. Which programs run on the gateway for that, and where do they come from?

## Decision drivers

- Samples come from strangers. A fault in what reads them must not open the gateway.
- One way to the app, which is there already, and no further port.
- Security updates for what the gateway runs, without waiting for a release of this project.

## Considered options

- A: `rtl_tcp` on the gateway, and the app fetches the samples over the network
- B: the radio platform's own `agent` and `dsp`, in containers as on any other remote machine
- C: the same two programs, as services of the gateway, with the libraries of Debian

## Decision outcome

Chosen option: "C". A needs an open port without sign-in or encryption and 32 Mbit/s for each
stick. B brings a container engine that runs as root, and images that nobody updates at night.

- **The programs are the platform's**, unchanged, from `sdr/cookie_jar_sdr`. They reach the app
  through the same connection as the serial devices.
- **Two services.** One opens the sticks and has no network. The other computes, and has no USB,
  no network and no key. Each has a user, a sandbox and a memory limit of its own.
- **Only RTL-SDR sticks.** One rule gives the sticks to the group of the first service, by the
  numbers that librtlsdr knows, and nothing is used before somebody admits it.
- **Debian's NumPy, aiohttp, msgspec and libusb.** They are older than those of the platform's
  images, so its tests have to pass with both.
- **librtlsdr is built here**, at the platform's commit, because the one of Debian 13 can hang
  when a transfer fails. Its source is in the package, as its licence asks.

### Consequences

- Good: samples never cross the network, only what somebody watches or listens to.
- Good: the gateway still has one open port, which is SSH.
- Bad / trade-off: the gateway's processor does the work, so an old one limits the sample rate.
- Bad / trade-off: a fault in librtlsdr is corrected only by a new package from this project.

## More information

- [ADR-0057](0057-build-the-radio-libraries-and-keep-them-apart.md)
- [Gateway for remote devices](../../gateway/README.md)
