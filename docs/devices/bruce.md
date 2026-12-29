# Bruce: device design and research (DEV-03)

!!! info "Status: design. Recommendation: keep file import, do not build a managed adapter yet"
    Facts are from the upstream `main` branch and wiki on 24 December 2026.
    Nothing here has been run against hardware.

## 1. Summary

Bruce is a rich handheld tool, but very little of what it hears comes out over
the cable. Its serial commands cover infrared, sub-GHz, files, settings and the
screen. For Wi-Fi they can join a network, scan the joined network, listen on a
port and start a sniffer that prints nothing itself. There is no command that
lists nearby networks or Bluetooth devices.

**Recommendation:** import its WiGLE files and stop there for now. A managed
adapter would yield network names and addresses without signal strength or
channel, which is less than any other board gives.

This is the owner's call. Decision D6 (16 December 2026) says that no firmware
is excluded and that one with a usable machine interface gets a managed adapter.
Bruce has such an interface only by way of a script we send it (section 3). If
the owner prefers coverage over quality, that route can be built.

## 2. Firmware and hardware

| Item | Value |
| --- | --- |
| Project | `pr3y/Bruce`, AGPL-3.0 |
| Latest release | 1.17 (12 November 2026) |
| Boards | M5Stack Cardputer, StickC Plus and Plus2, Core, Core2, CoreS3; LilyGO T-Embed, T-Deck, T-Display-S3 and others; CYD; several ESP32-C5 boards |
| Extra radios | CC1101, nRF24, PN532, infrared, where fitted |

## 3. What the serial line offers

| Group | Commands | Use here |
| --- | --- | --- |
| Identity | `info` | Version, commit, MAC, Wi-Fi state, device name |
| Wi-Fi | `wifi on`, `wifi off`, `wifi add`, `arp`, `listen`, `sniffer` | None gives a list of nearby networks |
| Sub-GHz, infrared | `subghz rx`, `ir rx` and their `tx` forms | No matching observation kind; the transmit forms are out of scope |
| Files | `storage` | Could read a wardriving file off the card |
| Remote control | `nav`, `options`, `loader` | Presses the device's buttons |
| Scripts | `js run_from_buffer <size>` | Runs a script sent over the cable |

Errors are printed as `ERROR:` and text.

### The script route

The firmware's scripts can call `wifi.scan()` and print to serial, so this
project could send a short script of its own that prints one record a line. It
would work, and it is not recommended:

- `wifi.scan()` returns the name, the address and the encryption type. It gives
  no signal strength and no channel, so the observation is poor and useless on a
  map.
- Sending code to the device for every scan is a wider door than any other
  adapter needs, and builds marked "lite" leave the interpreter out.

## 4. Capabilities

| Capability | Command | Decision |
| --- | --- | --- |
| `device.info` | `info` | Used to recognise the board. The MAC that it prints is not kept |
| Everything else | | Not offered |

Driving the menus with `nav` is rejected: it depends on the layout of the
screen and could start an attack by accident.

## 5. What would change the recommendation

- A serial command, or a `wifi.scan()`, that reports signal and channel. Worth
  a small upstream proposal.
- An owner decision to collect sub-GHz signals, which needs its own kind,
  capability and legal review.

## 6. Work

1. Confirm that a wardriving file from Bruce 1.17 imports cleanly through the
   receiver, and add a synthetic sample to its tests.
2. Nothing else until section 5 changes.

Host access for file import: none.
