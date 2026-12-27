# Commands: every board, every scan, every way to reach it

!!! info "Status: the code below is written and tested against stand-ins"
    The Biscuit's part is in use. The boards cannot be chosen in the app yet: that comes
    with the change that runs all devices on the platform layer. Until a board has passed
    the [hardware check](#hardware-check), read "works" as "works as its source code says".

This page lists the exact commands that The Cookie Jar sends to each approved board, how it
finds out which firmware is on a port, and how several devices share one scan. A test
compares the commands here with the code. Everything on this page receives. No attack
command of any firmware is in the code of the boards.

## Ways to reach a board

| Way | What it needs | Carries | State |
| --- | --- | --- | --- |
| **Bluetooth, through a proxy or the host's adapter** | Nothing on the host | A Biscuit | In use |
| **Bluetooth gateway** | A second ESP32 wired to the board, with the project's firmware | Any board that prints lines | Design approved ([ADR-0030](../architecture/decisions/0030-reach-boards-through-a-bluetooth-gateway-firmware-of-our-own.md)), firmware not written |
| **Serial cable** | A free USB port on the host, allowed in the app's options | Any board here | Code written, not in the app yet |
| **Serial over Wi-Fi** | An ESP32 with ESPHome's `serial_proxy`, and Home Assistant 2026.5 | Any board here | Ports are listed; the relay is not written. ESPHome calls this component experimental |

The adapter for a board is the same in every way: it sees lines (or frames) and does not
know how they came.

GhostESP, Marauder, Bruce, Evil-M5 and the sniffers do not send their results over Bluetooth
in a form that a proxy could pass on. A Bluetooth proxy alone therefore reaches a
Biscuit and nothing else in this table. The gateway is what gives the others that way.

## Who is there

A port says nothing about the firmware behind it, so the app asks. It first listens for two
seconds, because many boards restart when their port is opened and print their name.
Then it asks these questions, one after the other, until an answer fits exactly one board.
Each one ends whatever was typed before with an empty line.

| Order | Firmware | Sent | Recognised by |
| --- | --- | --- | --- |
| 1 | GhostESP | `version` | Its version report |
| 2 | ESP32 Marauder from 1.17.0 | `protocolinfo --machine cookiejar` | The `@MARAUDER:` record with our word in it. Older ones: the banner when they start |
| 3 | Evil-M5 | `json off`, `version` | Its version line |
| 4 | Bruce | `info` | `Bruce`, `SDK:` and `Device:` lines |
| 5 | Nordic or the project's own 802.15.4 sniffer | `shell echo off`, `sleep`, `version`, `channel` | Its version, or the answer about the channel |
| 6 | MeshCore and Meshtastic | One binary request each, on a new opening of the port | A reply that passes the checks of the protocol |

The four outcomes are: found, something answers that is not known, nothing answers, and
the port cannot be opened. A name of a network that happens to be "ESP32 Marauder" does
not count: only a whole line of its own does, or an answer to our own question.

## What is sent to scan

| Board | To hear | Start | Stop |
| --- | --- | --- | --- |
| GhostESP | Wi-Fi networks | `wdstream stop`, `wdstream start -wifi -ch auto` | `wdstream stop` |
| GhostESP | Bluetooth | `wdstream stop`, `wdstream start -ble` | `wdstream stop` |
| Evil-M5 | Wi-Fi networks | `json on`, `state`, then `scan_wifi`, then `detail_ssid <n>` for each | `json off` |
| 802.15.4 sniffer | Zigbee and Thread | `sleep`, `channel 11`, `channel`, `receive`, then the next channel | `sleep` |
| Marauder | Networks and stations | `scanall` | `stopscan` |
| Marauder | Beacons, probe requests | `sniffbeacon`, `sniffprobe` | `stopscan` |
| Marauder | Bluetooth | `sniffbt`, with `-t airtag`, `ibeacon`, `flipper`, `flock` or `meta` | `stopscan` |
| Marauder | Drones, position | `remoteid scan`, `gpsdata` | `stopscan` |
| Bruce | Nothing | Recognised, and then left alone: it has no command that lists networks | |

Before it starts anything the app also sends GhostESP `wdstream status`, to learn whether
this version has the stream at all.

**Marauder can be started and stopped, but what it finds cannot be read yet.** While it
scans it prints a name or an address, not both. It is therefore not offered for scans in
a group. Two ways out: captures from a real board, or asking it for each result after a
scan (`info -a <n>` prints name, address, channel and strength), as is done with Evil-M5.
The second looks better and needs a real board to confirm it.

### Biscuit

The Biscuit has by far the most scans. It takes a command as text over its own Bluetooth
service, and `stopscan` ends any of them.

| Scan in the app | Hears |
| --- | --- |
| `scan_all` | Networks and their clients |
| `wardriveall` | Networks, Bluetooth, Flock cameras, Meta devices |
| `btflockwardrive` | Bluetooth, Flock cameras |
| `scan_ap` | Networks |
| `sniff_beacon`, `sniff_probe`, `sniff_deauth` | Beacons, probe requests, disconnects |
| `sniff_pinescan`, `sniff_pwn` | Pineapples, Pwnagotchis |
| `packetcount` | How many frames |
| `sniffbt_all` | Bluetooth |
| `sniffbt` with a type | One kind: trackers, AirTag, SmartTag, Flipper, Axon, Meta, Meshtastic, iBeacon, Nyan Box, Biscuit |
| `sniffskim` | Card skimmers |
| `flockwardrive`, `flocksig` | Flock cameras |

### Mesh radios

MeshCore and Meshtastic speak in binary frames, not in lines, and listen all the time, so
nothing is started. A listener counts packets. A radio can also send, only when a person
asks for it in the interface. The [Meshtastic design](meshtastic.md) says more.

## One device or several

Every board does one job at a time. The operator chooses **what** to listen for and
**which** devices take part. The app decides who does what:

- **One device** takes turns through what was chosen, 60 seconds each.
- **Several devices** share it out. What only one of them hears goes to that one. The rest
  goes to where it causes the fewest turns, so that with enough boards nobody has to take
  turns and nothing is missed.
- **Everyone** is the other choice, for boards in different places: each listens for all
  that it can.
- What none of the chosen devices can hear is said before the start.

| Chosen | Devices | Who does what |
| --- | --- | --- |
| Networks, Bluetooth | One GhostESP | It alternates |
| Networks, Bluetooth | Two GhostESP | One on Wi-Fi, one on Bluetooth, no turns |
| Networks, clients, Bluetooth | Biscuit and GhostESP | Biscuit `scan_all`, GhostESP Bluetooth |
| Networks, Zigbee | GhostESP and a sniffer | Each its own |
| Clients, Zigbee | One GhostESP | Nothing: neither can be heard, and the page says so |

One device that refuses or drops out does not stop the others. After it is plugged in
again it goes on with its part. When somebody sends another command to a device of a group,
that person's command wins and the group leaves this device alone. Sixteen devices at most.

## From a plugged-in board to a device in the app

1. **The board shows up.** Home Assistant lists the serial ports of its machine and those of
   ESPHome serial proxies (from 2026.5), and from 2026.9 on who uses each. The app's
   Devices page shows that list. A Zigbee or Z-Wave stick in use appears with the name of
   its user, and cannot be chosen.
2. **The operator allows the port**, for a cable only: in the app's Configuration tab,
   from a list. The Supervisor then gives the app this port and no other. This step cannot
   be left out, and an app that could open every port on its own would be the wrong answer.
   Several ports can be allowed, one for each board.
3. **Ask who is there.** A button beside the port. Nothing is asked by itself, because even a
   question disturbs a stick that belongs to something else.
4. **Add.** The page shows the firmware, its version and what it can hear. The operator gives
   a name. From then on it is a device like any other, in the list, in groups and in Home
   Assistant.

On a Home Assistant before 2026.5 there is no list. Then the ports allowed in the options
are shown, without the name of a user, and the page says so.

## Hardware check

`scripts/board_check.py` tries a board on any computer that it is plugged into. It uses the
same code as the app: it asks who is there, runs each scan, stops it, and looks whether
the board is really quiet afterwards.

```bash
python -m pip install pyserial
python scripts/board_check.py /dev/ttyACM0
```

It prints the version, counts and what failed. It prints no name, no address and no line
from the board, so its output can be shared. An adapter counts as confirmed only when this
check has passed on a real board with that firmware.

## What is missing

In the order in which it is built:

1. The app runs its devices on the platform layer. The Biscuit moves first.
2. The option for ports, the list on the Devices page, asking and adding.
3. The choice of devices and topics for a group.
4. A pass of the hardware check for each board, and the corrections that it brings.
5. Marauder's results.
6. The relay for serial over Wi-Fi, in the integration.
7. The Bluetooth gateway's firmware.
