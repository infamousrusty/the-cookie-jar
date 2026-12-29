# The Cookie Jar's listener for the ESP32-C5, C6 and S3

A small firmware that says which networks and devices it hears: Wi-Fi, Bluetooth Low
Energy and, on the C5 and C6, 802.15.4 (Zigbee, Thread, Matter over Thread). It prints
[device lines](../../docs/ingest/device-lines.md) on its USB port, and hands them over
[live](../../docs/ingest/live-data.md) to The Cookie Jar over your Wi-Fi if you want that.
How to use it is in [docs/devices/listener.md](../../docs/devices/listener.md).

**It only listens.** What it sends is its own connection to the one network that you set,
and only after it has heard that network. `check_image.py` refuses a finished image that
calls anything else of the radios' drivers, or that has the functions for sending frames,
advertising or connecting in it.

Never run on a real board yet. In an emulator the S3's program was set up over its serial
port and handed its lines to the real receiver, with made-up devices in place of the radios.

## Build

With the ESP-IDF v5.5.7 container image, from the repository's folder:

```bash
mkdir -p dist
docker run --rm --network none \
  --volume "${PWD}/firmware/listener:/source:ro" --volume "${PWD}/dist:/dist" \
  espressif/idf:v5.5.7 /source/build.sh esp32c6 /dist
```

The same source gives the same file, byte for byte. The workflow
`.github/workflows/firmware.yml` builds all three with the image pinned by its digest.

## Layout

| File | What it is |
| --- | --- |
| `main/heard.c` | What one advertisement or frame says of its sender |
| `main/line.c` | The lines |
| `main/seen.c` | What was told already, and when to tell it again |
| `main/waiting.c`, `main/live.c`, `main/answer.c` | Lines that wait, numbered batches, and the receiver's answers |
| `main/gps.c`, `main/console.c` | A GPS receiver's lines, and the commands and settings |
| `main/radio_*.c`, `main/sender.c`, `main/ports.c`, `main/store.c`, `main/main.c` | What needs the chip: radios, the link, serial ports, stored settings |
| `host_test/host.c` | Everything above that line as a program for a computer. `bridge/tests/test_listener_firmware.py` runs it against the readers of the receiver and the app |
| `check_image.py` | What a finished image may and may not have |
