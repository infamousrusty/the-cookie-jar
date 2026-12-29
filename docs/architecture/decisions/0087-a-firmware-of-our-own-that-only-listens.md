---
status: accepted
date: 2026-12-29
deciders: infamousrusty
---

# 0087. A firmware of our own that only listens, for the ESP32-C5, C6 and S3

## Context and problem statement

The boards that the app reads run other people's firmware. Each prints in its own way, some
only for a person, all of them hold attacks beside their scans, and none sends what it hears
to the receiver by itself. An ESP32 costs a few pounds and has every radio that is needed.
What should run on one that is only there to listen?

## Decision drivers

- Defensive use first: a board that cannot attack is easier to leave running, and to explain.
- One format from the radio to the archive, with nothing to guess.
- A board on a charger, without a cable to the host, as in most homes.
- What was heard while the network was away is not lost at once.
- Few parts: this project has one maintainer.

## Considered options

1. **A firmware of our own that listens on every radio of the chip, prints device lines, and
   hands them over the live link.**
2. Adapters for more existing firmwares, and a change in each to send its lines.
3. ESPHome with components of our own.

## Decision outcome

Option 1.

- **It prints the project's [device lines](../../ingest/device-lines.md)**, on USB and over
  the [live link](0092-live-data-in-confirmed-batches.md), and has no format of its own.
- **It cannot send more than its own connection.** Bluetooth is built without the roles that
  advertise and connect. A check of the finished image allows the calls to the radios'
  drivers one by one, and refuses their functions for sending.
- **It says nothing until it has heard its network**, and trusts only the certificate that it
  was given.
- **Wi-Fi and Bluetooth listen together, Bluetooth and 802.15.4 in turns.** Espressif's table
  of what can run at once leaves no other way.
- **What decides something has no chip in it** and is tested on a computer against the readers
  of the receiver and the app: lines, repeats, batches, frames, settings.
- ESP-IDF v5.5.7 alone, with no component from elsewhere.

The adapters for other firmwares stay. The [802.15.4 sniffer](../../devices/esp32-c6-h2.md)
stays too: it hears more on that one radio. The
[Bluetooth gateway](0030-reach-boards-through-a-bluetooth-gateway-firmware-of-our-own.md)
is another way out for the same lines, for a host without Wi-Fi in reach, and is not
part of this.

Option 2 needs somebody else's agreement for each firmware, and leaves the attacks on the board.
Option 3 brings updates and set-up over the network for free. But its own components hold the
radios, so ours would compete with them for Wi-Fi channels and Bluetooth, and listening on
802.15.4 would still be ours to write.

### Consequences

- Good: one small adapter reads it, and the receiver needed nothing.
- Good: the operator types no scan command. It listens from the first second.
- Bad: we maintain a firmware for three chips, and Espressif's versions.
- Bad: no update over the network yet, and settings are typed at a serial port.
- Bad: the token is on the chip without encryption. It can be withdrawn at any time.

## More information

[How to use it](../../devices/listener.md). Not yet run on a real board.
