# Every radio, every way in

!!! info "Status: built and tested in simulation"
    The common link, the serial and network routes and the relay through Home Assistant are
    written. The tests run the app's own code through a real Home Assistant core to
    stand-ins for the boards. Boards can be added in the app. **No real board has been tried
    yet.**

A board does not care how a command reaches it, and an adapter should not either. So there
is one link layer. Whatever is between the app and a radio, it comes down to three things:
read bytes, write bytes, close. This page says which ways there are, which radio can be
reached by which, how safe each is, and what each board adds.

## The layers

```text
Adapter          what a firmware says and may be told (GhostESP, MeshCore, a sniffer ...)
Session          one device: who is it, scan, stop, start again after a loss
Lines or frames  transports/lines.py, and frames for the binary radios
Kept link        transports/link.py: opens again, gives way, never sends half a command
Opener           the only part that differs: cable, network, Home Assistant, gateway
```

A new way in is one new opener and one line in `routes.py`. No adapter changes. A new
firmware is one new adapter, and works by every way that its radio offers.

## The ways in

| Way | Address in the app | What it needs | State |
| --- | --- | --- | --- |
| Serial cable | `/dev/serial/by-id/...` | A USB port of the host, allowed in the app's options | Written |
| The radio's own network | `host:port`, local network only | A radio with Wi-Fi: MeshCore and Meshtastic | Written |
| Bluetooth, by proxy or the host's adapter | Kind of console and Bluetooth address | An ESPHome proxy with active connections, or a Bluetooth adapter in Home Assistant | Written |
| Serial over Wi-Fi | `esphome-hass://...` | An ESP32 with ESPHome's `serial_proxy` wired to the board, and Home Assistant 2026.5 | Written. ESPHome calls it experimental |
| A gateway machine | The id of the gateway and of its device | The project's [gateway](../gateway/README.md) with the boards plugged into it, and the radio platform switched on, which lets it in | Written. Tested with the gateway's own program and simulated boards |
| The project's own Bluetooth gateway | A second ESP32 wired to the board | Firmware of our own, with a sealed link ([ADR-0030](../architecture/decisions/0030-reach-boards-through-a-bluetooth-gateway-firmware-of-our-own.md)) | Design approved, not written |

## What each firmware offers, from its source

| Firmware | Serial | Bluetooth | Network |
| --- | --- | --- | --- |
| Biscuit | Not used by the app | **Yes.** Its own service, no pairing | Not used by the app |
| GhostESP 2.2.2 | **Yes**, 115200 | **Yes, with a second board.** `blebridge` on another GhostESP board, wired to the first with three wires | A web page for people |
| Bruce 1.17 | Yes | **Yes, by itself.** The whole console on Nordic's UART service, no pairing | A web page with a login |
| Marauder 1.22 | Yes | No | No |
| Evil-M5 2.0 | Yes | Not found in what was read | A web page |
| 802.15.4 sniffers | Yes | No | No |
| The project's [listener](listener.md) | Yes | No | **Yes**, by itself: it hands its lines to the receiver |
| MeshCore companion | Yes, binary | With a PIN | **Yes**, binary, in its Wi-Fi builds |
| Meshtastic | Yes, binary | With a PIN, unless that is switched off | **Yes**, binary, port 4403 |

An earlier version of these pages said that a Bluetooth proxy reaches a Biscuit and nothing
else. That was wrong: Bruce and a pair of GhostESP boards offer their consoles too.

**Why a mesh radio is not reached through a Bluetooth proxy.** The app has
no Bluetooth link for mesh radios, and an ESPHome proxy as it comes cannot answer their PIN.
For Meshtastic a proxy can be configured to answer a fixed PIN, radio by radio, as
[its integration describes](https://github.com/meshtastic/home-assistant#readme). MeshCore's
[integration](https://github.com/meshcore-dev/meshcore-ha#readme) says that a proxy does not
work with its PIN. Switching the PIN off is no way round it: then everybody within range can
connect to the radio. Use the cable or the radio's Wi-Fi.

## Boards for the job

| Board | Firmware | Ways in | Hears |
| --- | --- | --- | --- |
| LilyGO T-Dongle-C5 | GhostESP `TDongleC5` | Serial, serial over Wi-Fi, or `blebridge` | Wi-Fi 2.4 and 5 GHz, clients, Bluetooth |
| LilyGO T-Dongle-S3 | GhostESP `TDongleS3` | The same | The same on 2.4 GHz |
| Seeed XIAO ESP32-S3, C5 | GhostESP `xiao_esp32s3`, `xiao_esp32c5` | The same | The same |
| Seeed XIAO ESP32-S3 | Bruce | Bluetooth by itself | Nothing the app can read yet |
| Seeed XIAO ESP32-C6 | The project's sniffer | Serial | Zigbee and Thread |
| Seeed XIAO nRF52840 | Nordic's sniffer | Serial | Zigbee and Thread |
| Heltec V3, V4 | MeshCore or Meshtastic | Serial, or its Wi-Fi | LoRa mesh |

That a build exists comes from the firmwares' lists of boards. Whether the wires for
`blebridge` can be reached on a stick is not checked: a T-Dongle has few free pins.

## The relay in Home Assistant

A Bluetooth proxy belongs to Home Assistant, and the app has no way to use one directly. So
the integration has two commands for the app: open a link to a board, and send a line over
it. What the board prints comes back as events. The link ends when the app closes it or
loses its connection to Home Assistant, so a board is never left occupied.

Home Assistant loads an integration that has an entry, and a Biscuit is one. Somebody who
has boards and no Biscuit needs these commands too. So when the app is told to ask a board
behind Home Assistant who it is, and The Cookie Jar has no entry there, the app adds one: "Other
boards", under **Settings > Devices & services**. It has no settings, devices or entities.
The same choice is in the integration's own set-up form. Delete the entry when no such
board is left. An entry that was disabled is left as it is.

What protects it:

- **Administrators only**, and opening a link is in the [audit log](../audit-log.md).
- **Only lines that receive.** The integration has a list of the questions, scans and stops
  that the adapters use (`board_links.py`), and passes on nothing else. These firmwares have
  attacks, and none is on the list. A fault in the app, or somebody who took it over,
  cannot start one through this relay.
- **Only known consoles.** The app names a kind of console, never a Bluetooth
  characteristic. Of serial ports only ESPHome's are allowed, never a path or address.
- **Four links at most**, one for each board, and never one to a Biscuit, which has its own.

What it cannot protect: the consoles of Bruce and `blebridge` ask for no pairing and are not
encrypted. **Whoever is within Bluetooth range can send them any command, attacks included,
and can read what they print.** That is how these firmwares are made. Use this way to try a
board; for a permanent place prefer a cable, or the project's own gateway.

## Finding boards nearby

Home Assistant collects the advertisements of every proxy. The app asks for them and
suggests the devices with a known service. Bruce, MeshCore and many other devices share
Nordic's service, so a suggestion is only that: the board is then asked who it is, as on a
serial port, and the operator adds it. A mesh radio is listed with the reason why it
cannot be used this way. Where only proxies without active connections hear a board, the app says
that too.

## What each board adds, in order

| Step | Function | Firmware and command | What it needs in the app | State |
| --- | --- | --- | --- | --- |
| 1 | Networks and Bluetooth | GhostESP `wdstream` | Nothing | Written |
| 2 | Wi-Fi clients and their network | GhostESP `scansta` | Nothing | Written |
| 3 | Zigbee and Thread devices | The sniffers | Record of its own | Written |
| 4 | Mesh nodes, messages | MeshCore, Meshtastic | Record and page of its own | Written, in a change of its own |
| 5 | Drones: identity, position, height, speed | GhostESP `aerialscan`, then `aeriallist` for each | A new record | Designed below |
| 6 | Trackers, Flippers, skimmers, Flock cameras | GhostESP `bledetect`, `flockscan` | A kind for finds, with the Biscuit's words for them | Designed below |
| 7 | Networks, clients, trackers, drones | Marauder, by asking after a scan: `list -a`, `list -c`, `info -a <n>` | The conversation that Evil-M5's adapter has | Planned. A real board should confirm the format first |
| 8 | Remote controls, tags, infrared | Bruce `rf rx`, `rfid read`, `ir rx`, with the radio module for it | New kinds | Later |

**Drones.** GhostESP prints a drone once, at its first message, when most of it is not known
yet. The full record is in the list, so the adapter has to start the scan, ask for the
list every few seconds, and read each entry. The new record holds the identity, the kind of
broadcast, status, position, height, speed and direction. Remote ID also broadcasts where
the **pilot** stands. That is personal data, and the app will not keep it unless the
operator switches that on.

**Finds.** The Biscuit already reports trackers, skimmers and cameras as finds. GhostESP's
results get the same words, so that both appear in one list. Where the board prints a
Bluetooth address, the order of its bytes has to be checked on a real one first.

**Attacks** of these firmwares are not on this list. Each would need its own capability, the
three interlocks and the owner's decision
([ADR-0021](../architecture/decisions/0021-adapter-architecture-and-offensive-policy.md)),
and it would not pass this relay.
