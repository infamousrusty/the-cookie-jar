---
status: accepted
date: 2026-12-28
deciders: infamousrusty
---

# 0063. Speak to ESP32 boards by their published protocol, and to the streaming S31 through SoapySDR

## Context and problem statement

The firmware ESP-SDR makes a receiver out of an ESP32. There are two of them. The ordinary one
runs on ten families of chips and speaks lines of text and binary frames over a serial port. The
other one is an experiment for the ESP32-S31, streams up to 40 million samples in a second, and
speaks JSON and packets over USB or Ethernet. Both, and most that is written around them, are
under the GPL, and this project is not. How does the platform reach these boards?

## Decision drivers

- Only what a board really does may be offered, and what it does differs from chip to chip.
- Bursts must not look like a stream, and a chip's own spectra must not look like samples.
- The code of this repository stays under its own licence.
- The part of the platform that has the devices has no network.
- Little of what is new and still changing should have to be maintained here.

## Considered options

1. **A driver of our own for the ordinary firmware, written after its published protocol, and
   SoapyESPSDR for the streaming firmware.**
2. Drivers of our own for both.
3. The bridge of a third party that puts a board into a network behind an rtl_tcp server.
4. A firmware of our own.

## Decision outcome

Chosen option: 1.

- **One driver, `espsdr`, for all ten chips.** The board says at the start which chip it is and
  what it has, and that counts. The table of the chips only adds what no board says: where
  reception was tried. The continuous stream of the ESP32-S3 is one of the ways of delivery of
  this driver and not a radio of its own, because it is the same firmware on the same port.
- **It never says anything but the words in a list.** None of them transmits, writes to the chip
  or changes the firmware.
- **`soapy` for the S31**, with the module SoapyESPSDR at a fixed commit. Its samples need 40 MB
  a second over USB without a pause, which is work for a program in C++, and the module is there
  and is kept up by the makers of the firmware. It is off until somebody lists the board, and
  the console calls it experimental.
- The two libraries that this module needs, curl and jsoncpp, are linked into it. curl is built
  with HTTP and nothing else.
- **The port is handed to the agent by name**, in a Compose file of its own. A rule for every
  board with the maker's number would hand over each ESP32 of the machine, whatever it does.

Option 2 would mean a USB transfer engine of our own for something that its authors call an
experiment. Option 3 was read in its source: it names another sample rate than the board
delivers, so every frequency beside the middle would be wrong. Option 4 is another project.

### Consequences

- Good: a new chip is a line in a table, and a new version of the protocol is refused with a
  clear word until somebody has looked at it.
- Good: the driver can be tested without a board, frame by frame, with every fault.
- Bad / trade-off: a change of the protocol has to be followed here.
- Bad / trade-off: a board that was pulled out needs a restart of the agent's container, because
  Docker hands over a device and not a socket.
- Bad / trade-off: the S31 by Ethernet does not work from the container for network radios,
  because it answers to a port that is chosen anew each time.
- Bad / trade-off: the agent's image is under GPL-3.0 as a whole. It already was (ADR-0057).
- Security impact: the streaming firmware has a control page without a sign-in. It belongs into
  a network of its own, or on USB.

## More information

- [ESP32 boards as receivers](../../sdr/ESP32_INTEGRATION.md)
- [ESPARGOS/esp-sdr](https://github.com/ESPARGOS/esp-sdr),
  [ESPARGOS/SoapyESPSDR](https://github.com/ESPARGOS/SoapyESPSDR)
