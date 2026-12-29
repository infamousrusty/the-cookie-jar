# Boards: designs and order

Each board has one design here, written and reviewed before its adapter is
built. This page compares them and records what they have in common. Upstream
sources were read in December 2026; nothing on this page has been run
against hardware.

The adapters for GhostESP, the nRF52840, Evil-M5 and the project's own two
firmwares are written and tested against stand-ins, and boards with them can be added in the
app. They run beside the Biscuit, which keeps the code that it had.

**[Commands](commands.md)** lists what is sent to each board, how the app finds out which
firmware is on a port, and how several devices share one scan.
**[Every radio, every way in](transit.md)** shows the ways to reach each board, by cable,
Bluetooth proxy or network, and what each adds.

## Comparison

| Section | Board or firmware | What it adds | Machine-readable over serial | Needs a contract change | Verdict |
| --- | --- | --- | --- | --- | --- |
| DEV-01 | [ESP32 Marauder](marauder.md) | Wi-Fi and BLE scans, Remote ID | No. Text for people | No | Command side merged; decoder waits for real captures |
| DEV-02 | [GhostESP](ghostesp.md) | Wi-Fi 2.4 and 5 GHz and BLE, live | **Yes.** `wdstream`, one record a line | No | **Adapter written** |
| DEV-03 | [Bruce](bruce.md) | Wi-Fi scan only, without signal or channel | Only through a script we send it | No | Import files; managed adapter not worth it yet |
| DEV-04 | [Evil-M5](evil-m5.md) | Wi-Fi scan and state | Partly. JSON on request | No | **Adapter written**, for the scan only |
| DEV-06 | [Meshtastic](meshtastic.md) | A new kind: LoRa mesh nodes | Yes, but binary | **Yes:** frames, and a new kind | Build after the contract change |
| DEV-07 | [nRF52840](nrf52840.md) | A new kind: 802.15.4 (Zigbee, Thread) | **Yes.** One frame a line | New kind only | **Adapter written** |
| DEV-08 | [ESP32-C6 and H2](esp32-c6-h2.md) | 802.15.4 on Espressif chips | **Yes**, with the project's firmware | None beyond DEV-07 | **Firmware written**; the adapter is the one of the nRF52840 |

The project's own [listener](listener.md) for the ESP32-C5, C6 and S3 is not in this table,
because it is not somebody else's firmware: it hears Wi-Fi, Bluetooth and 802.15.4 at once and
prints the project's own [device lines](../ingest/device-lines.md), or sends them over Wi-Fi.

DEV-05 (M5PORKCHOP) was dropped by the owner on 23 December 2026; its files can
still be imported.

## What is left, in order

1. **A capture from a real board** for each adapter, and corrections from it.
   **GhostESP** first: it runs on an ESP32-C5 or C6, names every field, and sends
   network names as hex, so no name can break the parser.
2. **DEV-06, the mesh radios**, on the same additions.
3. **DEV-03 Bruce** stays with file import until its firmware reports signal
   strength and channel.
4. **The Biscuit moves to the platform layer.** Then one path serves every device. Boards
   only listen at least until that is done.

## What every serial board shares

- **Host access**, for a cable. One entry on the allow-list: the serial device the operator
  picks, through an app option that is a list of `device(subsystem=tty)`. The
  Supervisor then gives the app that device and no other. `uart: true` is not
  used: it would grant every serial port on the host, including a Zigbee or
  Z-Wave stick. No board here needs `usb`, `udev`, `host_network` or a
  privilege.
- **Nothing opens until it is chosen.** With the option unset the app has no
  serial access at all.
- **Do not steal a radio.** An nRF52840, C6 or H2 may already be the host's
  Zigbee or Thread adapter. The port is opened exclusively, and the setup page
  has to say that a stick used by another integration cannot be used here.
- **Identity.** An adapter declares a board identified only when it has seen
  that firmware's own banner or answer. It never guesses from the USB name. Until then
  the board is sent nothing but that question
  ([ADR-0070](../architecture/decisions/0070-boards-that-say-who-they-are-and-what-they-hear.md)).
- **Attacks.** All six designs start with receiving and scanning. The attack
  functions of these firmwares are not mapped. Each needs its own capability
  id, the three interlocks, the attestation and the owner's decision
  ([ADR-0021](../architecture/decisions/0021-adapter-architecture-and-offensive-policy.md)).
- **A device's own controls stay on the device.** GhostESP, Bruce and Evil-M5
  accept every function over an unauthenticated serial line, with no
  confirmation. The adapter's allow-list is therefore the only limit, and it is
  never bypassed with a raw command box.
- **Personal data.** Names, addresses and positions follow the rules already in
  force: hashed by default, never logged, never in a test sample.

## Contract changes the owner should know about

| Change | For | Why |
| --- | --- | --- |
| **Made:** observation kind `ieee802154` with a record of its own, and capability `ieee802154.scan` (passive) | DEV-07, DEV-08 | The four kinds before were Wi-Fi access point, Wi-Fi station, BLE and Bluetooth Classic |
| Observation kind `lora_node` and capability `lora.listen` (passive) | DEV-06 | As above |
| **Prepared:** a transport that yields frames as well as lines | DEV-06 | `Transport.lines()` yields text; Meshtastic sends length-prefixed binary |

These are additions under [ADR-0024](../architecture/decisions/0024-contract-versioning.md);
nothing that exists changes. Each would come with its own record and schema
update, in the pull request of the board that first needs it.

## Licences

This project is Apache-2.0. Talking to a firmware over a cable does not make
it part of this project. Shipping its code would.

| Firmware | Licence | Consequence |
| --- | --- | --- |
| GhostESP | GPL-3.0 | Talk to it only; no code or test sample copied |
| Bruce | AGPL-3.0 | As above |
| Evil-M5 | MIT, with two copyleft files | As above |
| Meshtastic firmware, protobufs and Python library | GPL-3.0 | The library and the generated protobuf code must not be bundled; see the design |
| Nordic 802.15.4 sniffer host script | Nordic five-clause, Nordic chips only | Not used; the line format is parsed by our own code |

This is an engineering reading and not legal advice.
