# 802.15.4 sniffer for the ESP32-C6, C5 and H2

A small firmware that listens to Zigbee, Thread and Matter-over-Thread radio
frames and prints who sent each. It is made for The Cookie Jar and speaks the same
lines as Nordic's sniffer for the nRF52840, so one adapter serves both. The design
is in [docs/devices/esp32-c6-h2.md](../../docs/devices/esp32-c6-h2.md).

**It only listens.** The program never sends, turns off the acknowledgements that the
chip would send by itself, and `check_image.py` refuses a finished image that contains
the driver's transmit function.

**It prints the header only.** A frame is cut on the chip after the address of its
sender. What it carries never reaches the cable. A frame that names no sender is not
printed at all.

Not yet run on a real board.

## Commands

At 115200 baud, on the chip's own USB port or on its first serial port. Frames go to
the port that gave the last command.

| Command | Answer |
| --- | --- |
| `version` | `cookiejar-sniffer802154 1.0.0 (esp32c6)` |
| `channel` | The channel, for example `11` |
| `channel <11 to 26>` | None. Also ends listening |
| `receive` | None, then one line for each frame |
| `sleep` | None. Ends listening |
| `shell echo off` | None. It never echoes; Nordic's sniffer does |

`failed` and `unknown command` are the only other answers. A frame looks like this,
with four zeros where Nordic's sniffer has the checksum:

```text
received: 61882a621a000001000000 power: -61 lqi: 200 time: 1234567
```

## Build

With the ESP-IDF v5.5.7 container image, from the repository's folder:

```bash
mkdir -p dist
docker run --rm --network none \
  --volume "${PWD}/firmware/sniffer802154:/source:ro" --volume "${PWD}/dist:/dist" \
  espressif/idf:v5.5.7 /source/build.sh esp32c6 /dist
```

The same source gives the same file, byte for byte. The workflow
`.github/workflows/firmware.yml` builds all three with the image pinned by its digest.

## Flash

This replaces whatever is on the board. Use a board that is **not** your Zigbee or
Thread adapter: that network would stop.

```bash
esptool --chip esp32c6 write-flash 0x0 sniffer802154-1.0.0-esp32c6.bin
```

## Layout

| File | What it is |
| --- | --- |
| `main/sniffer.c` | Commands, the cut, and the lines. No chip in it |
| `main/main.c` | The radio and the two ports |
| `host_test/host.c` | The first one as a program for a computer. `bridge/tests/test_sniffer802154_firmware.py` runs it against the app's adapter |
| `check_image.py` | What a finished image may and may not have |
