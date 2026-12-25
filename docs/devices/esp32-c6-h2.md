# ESP32-C6 and ESP32-H2: device design and research (DEV-08)

!!! info "Status: design, not yet implemented"
    Facts are from ESP-IDF `master` and GhostESP `v2.2.2` on 24 December 2026.
    Nothing here has been run against hardware.

## 1. Summary

These are chips and not firmwares, and the two need different answers.

- **ESP32-C6: no adapter of its own.** With GhostESP on it, the
  [DEV-02 adapter](ghostesp.md) drives it for Wi-Fi and BLE.
- **ESP32-H2: nothing ready-made fits.** GhostESP does not support it, and it has
  no Wi-Fi. What it can add is 802.15.4, and for that it needs a small firmware
  written here.

**Recommendation:** treat C6 as done with DEV-02. Build the H2 firmware only if
the operator wants Zigbee and Thread data and has no nRF52840. The owner has a C6,
which can run the same firmware.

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

## 4. The proposed firmware

ESP-IDF's receive callback already gives the channel, signal, link quality and
time of each frame. A small firmware can print them **in exactly the format of
Nordic's sniffer**, and accept the same four commands:

```text
received: <hex> power: <dBm> lqi: <n> time: <microseconds>
```

Then one adapter, the one from [DEV-07](nrf52840.md), serves an nRF52840, a C6,
a C5 and an H2, and DEV-08 adds no Python beyond recognising the identity line.

Compared with Nordic's, two improvements are cheap:

- **Send the header only.** The payload is cut on the device and never crosses
  the cable.
- **Identify itself.** `version` answers with a fixed name and a version.

Properties to keep:

- Receive only. The transmit function is not linked in, and a build check
  asserts it.
- ESP-IDF pinned by version and container digest; the image built in CI and
  signed with the release, like the app image.
- Flashed by the operator, from a browser or with `esptool`. The app does not
  flash devices.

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

## 8. Open questions

| Question | For |
| --- | --- |
| Is a project firmware wanted, with its upkeep? | Owner |
| Can the image be verified with the same signature check as the app image? | The build |
