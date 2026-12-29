# ESP32-C6 and ESP32-H2: device design and research (DEV-08)

!!! info "Status: firmware written, not yet released, never run on a board"
    The firmware is in
    [`firmware/sniffer802154`](https://github.com/infamousrusty/the-cookie-jar/tree/main/firmware/sniffer802154)
    and builds with ESP-IDF v5.5.7 for the C6, C5 and H2. The adapter is the one of the
    [nRF52840](nrf52840.md).

## 1. Summary

These are chips and not firmwares, and the two need different answers.

- **ESP32-C6: no adapter of its own.** With GhostESP on it, the
  [DEV-02 adapter](ghostesp.md) drives it for Wi-Fi and BLE.
- **ESP32-H2: nothing ready-made fits.** GhostESP does not support it, and it has
  no Wi-Fi. What it can add is 802.15.4, and for that it needs a small firmware
  written here.

A C6 or C5 can run any of three: GhostESP for Wi-Fi and Bluetooth, this
firmware for Zigbee and Thread alone, or the project's [listener](listener.md) for all of
them in turn.

## 2. Radios

| Chip | Wi-Fi | BLE | 802.15.4 | Firmware today |
| --- | --- | --- | --- | --- |
| ESP32-C6 | 2.4 GHz | Yes | Yes | GhostESP |
| ESP32-H2 | None | Yes | Yes | None suitable |
| ESP32-C5 | 2.4 and 5 GHz | Yes | Yes | GhostESP |

## 3. Ready-made options for 802.15.4

| Option | Output | Why not |
| --- | --- | --- |
| GhostESP `capture -802154` | PCAP file on the SD card; binary on the serial line when that fails | Whole frames, binary, mixed with console text |
| ESP-IDF example `ieee802154_cli` | A hex dump over several lines | No signal, link quality, channel or time, and its last line reads past the end of the frame |

## 4. The firmware

ESP-IDF's receive callback gives the signal, link quality and time of each frame.
The firmware prints them **in exactly the format of Nordic's sniffer**, and accepts
the same commands:

```text
received: <hex> power: <dBm> lqi: <n> time: <microseconds>
```

So one adapter, the one from [DEV-07](nrf52840.md), serves an nRF52840, a C6, a C5
and an H2. Compared with Nordic's, it does two things more:

- **It sends the header only.** The frame is cut on the device after the sender's
  address. A frame without a sender is not sent at all.
- **It says what it is.** `version` answers with a fixed name, a version and the chip.

It only receives:

- The chip would acknowledge frames by itself. ESP-IDF v5.5.7 starts with that
  switched on, and `esp_ieee802154_set_promiscuous(true)` switches it off.
- A check of the finished image refuses one that has the driver's transmit function,
  or a program that calls anything of the driver beyond seven listed functions.

It is flashed by the operator, from a browser or with `esptool`. The app does not
flash devices. ESP-IDF is pinned by version and container digest, and the same source
gives the same file.

This adds a firmware for the project to maintain: a build, a release file and a
toolchain to keep current. That is the real price, and the reason it is last.

## 5. Capabilities

| Capability | Chip and firmware | From |
| --- | --- | --- |
| `wifi.scan.ap`, `ble.scan` | C6 or C5 with GhostESP | DEV-02 |
| `ieee802154.scan` | C6, C5 or H2 with the project's firmware | DEV-07 |

One board does one job at a time, depending on what is flashed.

## 6. Host access

The chosen serial device, and nothing else. All three chips have USB
Serial/JTAG built in, so no bridge chip is involved.

As with the nRF52840, first make sure that the board is not the host's Zigbee or
Thread adapter.

## 7. Accepted when

- The DEV-07 test samples pass unchanged against the firmware's output.
- The build contains no transmit call, and a frame's payload never appears on
  the serial line.
- The image is reproducible from the pinned toolchain.
- A C6 lists a known Zigbee device of the operator's on its right channel.

## 8. Open work

| What | When |
| --- | --- |
| Attach the three images to a release, with checksums and the release's signature | With the release in which the board can be chosen |
| A run on a real C6, C5 or H2 | Before that release |
