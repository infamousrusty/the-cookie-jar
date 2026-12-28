# Hardware support

!!! warning "No radio has been tested with this platform yet"
    The tables say what the makers and the authors of the firmware state, and what
    their source code does. A radio counts as supported only when its row in
    [section 4](#4-runs-on-real-hardware) is filled in.

## 1. The radios

| | NESDR SMArt v4 | ESP32, ordinary firmware | ESP32-S3 sample stream | ESP32-S31 streaming firmware |
| --- | --- | --- | --- | --- |
| Range | about 25 to 1750 MHz | round its own bands, see section 3 | 1850 to 2750 MHz | 2150 to 2800 MHz |
| Samples | Continuous | Single bursts | Continuous, 15.6 to 250 kS/s | Continuous, 4 to 20 MS/s by USB, up to 40 MS/s by Ethernet |
| Heard at once | 2.4 MHz; up to 3.2 MHz with possible losses | up to 69 MHz, by chip | up to 250 kHz | up to 40 MHz |
| Audio | Yes | No | Possible, with little to hear there | No |
| Gain | 29 steps in dB | An index, not dB | An index | An index |
| Frequency correction | Yes, in ppm | No | No | No |
| Says when tuning fails | With the driver `rtlsdr` | No | No | No |
| State | Built, not tested on hardware | Built, not tested on hardware | Built, not tested on hardware | Built, experimental, not tested on hardware |

A stick on another machine is reached through SoapyRemote or rtl_tcp. That is built as
well, and not tested on hardware. Other receivers that SoapySDR has a module for are
possible later. Their capabilities are asked of them, and nothing is assumed. The page
about [drivers](DRIVER_ADAPTERS.md) says what each way can do.

## 2. RTL-SDR sticks

All sticks with an RTL2832U answer with the same USB numbers. The software cannot
tell a SMArt v4 from another model, so:

- the operator chooses the model, and the tuner chip, which can be read, limits it;
- **no bias tee is offered**, and none is assumed;
- nothing is offered that only the XTR or SMArTee models have.

The stick does not report lost samples. The platform compares what came with the clock,
so a number of missing samples is an estimate. The library reports success also when the
tuner did not hold the frequency, and writes a line instead. For the R820T and R828D
tuners that line is read. For all others it is shown as unknown.

Linux takes such a stick for a television receiver. `sudo sdr/host/install.sh` keeps that
driver away and gives the stick to a group of its own. On a machine without udev, that
group has to get the right to read and write the device in `/dev/bus/usb` in another way.

## 3. ESP32 boards with ESP-SDR

Source: [ESPARGOS/esp-sdr](https://github.com/ESPARGOS/esp-sdr), October 2026,
protocol version 6. *Received* is where its authors received a test tone, with one
board of each chip. The firmware accepts 100 to 6000 MHz everywhere, and accepting a
frequency does not mean that it is received. **An ESP32 is not a general receiver.**

| Chip | Received (MHz) | Longest burst (samples) | Native USB | Listens without a break | Snapshots by the chip |
| --- | --- | --- | --- | --- | --- |
| ESP32 | 1850 to 2850 | 16,380 | no | no | 256 to 2048 points |
| ESP32-C2 | 1850 to 2950 | 8,190 | no | no | 256 to 2048 points |
| ESP32-C3 | 1850 to 2750 | 16,380 | yes | no | 256 to 2048 points |
| ESP32-C5 | 2200 to 2650, 5180 to 5800 | 16,380 | yes | no | 256 to 2048 points |
| ESP32-C6 | 1950 to 2850 | 16,380 | yes | 256 points | 512 to 2048; by serial line from 256 |
| ESP32-C61 | 2200 to 2850 | 16,380 | yes | 256 points | 512 to 2048; by serial line from 256 |
| ESP32-H2 | 2300 to 2650 | 16,380 | yes | no | 256 to 2048 points |
| ESP32-S2 | 1850 to 2750 | 12,284 | yes | no | 256 to 2048 points |
| ESP32-S3 | 1850 to 2750 | 16,380 | yes | 256 to 2048 points | none |
| ESP32-S31 | 2150 to 2850 | 16,380 | yes | 256 to 2048 points | by serial line only |

*Listens without a break* is by native USB only, and only a few percent of what is
heard goes into a spectrum. By serial line every spectrum is a snapshot.

A continuous stream of **samples** exists on two chips only: on the S3 by native USB
with the ordinary firmware, and on the S31 with a program of its own that replaces
the ordinary one and is reached through SoapySDR. How to set up either is under
[ESP32 boards](ESP32_INTEGRATION.md). The S3 streams 16-bit samples up
to 125 kS/s; at 250 kS/s only 8-bit samples arrive whole. It is also the only chip
that tunes in steps of 1 kHz. The others have steps of 1 MHz.

**An ESP32 is not silent.** The platform cannot ask it to transmit, but the maker's
radio code in the chip calibrates itself at the start and in the background, and the
authors of ESP-SDR say that this can still transmit. Opening the port of some boards
restarts them, and with that the calibration.

ESP-SDR is licensed under GPL-3.0-or-later. This platform speaks its documented
protocol and contains none of its code. The image of the agent holds SoapyESPSDR, which is
under the same licence, with its source.

## 4. Runs on real hardware

A row comes from [`sdrctl probe`](DRIVER_ADAPTERS.md#5-test-a-radio-of-yours).

| Date | Radio | Connection | Machine | Version | Result |
| --- | --- | --- | --- | --- | --- |
| | none yet | | | | |
