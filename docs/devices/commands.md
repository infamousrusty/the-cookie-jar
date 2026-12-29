# Commands: every board, every scan, every way to reach it

!!! info "Status: in the app, and tested against stand-ins"
    The Biscuit's part is in use. The boards can be added, and none has been tried yet. Until
    a board has passed the [hardware check](#hardware-check), read "works" as "works as its source code says".

This page lists the exact commands that The Cookie Jar sends to each approved board, how it
finds out which firmware is on a port, and how several devices share one scan. A test
compares the commands here with the code. Everything on this page receives. No attack
command of any firmware is in the code of the boards.

## Ways to reach a board

By cable, over the radio's own network, over Bluetooth through a proxy, or over Wi-Fi
through an ESPHome device. [Every radio, every way in](transit.md) says which board has
which, and how safe each is. The commands on this page are the same in every way: an
adapter sees lines (or frames) and does not know how they came.

## Who is there

A port says nothing about the firmware behind it, so the app asks. It first listens for two
seconds, because many boards restart when their port is opened and print their name.
Then it asks these questions, one after the other, until an answer fits exactly one board.
Each one ends whatever was typed before with an empty line.

| Order | Firmware | Sent | Recognised by |
| --- | --- | --- | --- |
| 1 | The project's own listener, GhostESP | `version` | The first line of the [device lines](../ingest/device-lines.md), or GhostESP's version report |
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
| The project's listener | Networks, Bluetooth, Zigbee and Thread, one of them or all at once | `lines on` | `lines off` |
| GhostESP | Wi-Fi networks | `stop`, `wdstream stop`, `wdstream start -wifi -ch auto` | `stop`, `wdstream stop` |
| GhostESP | Wi-Fi clients | `stop`, `wdstream stop`, `scansta` | `stop`, `wdstream stop` |
| GhostESP | Bluetooth | `stop`, `wdstream stop`, `wdstream start -ble` | `stop`, `wdstream stop` |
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

Every board does one job at a time, except the project's [listener](listener.md), which
hears everything at once and never takes turns. The operator chooses **what** to listen for and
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
| Probe requests, Zigbee | One GhostESP | Nothing: neither can be heard, and the page says so |

One device that refuses or drops out does not stop the others. After it is plugged in
again it goes on with its part. When somebody sends another command to a device of a group,
that person's command wins and the group leaves this device alone. Sixteen devices at most.

A board takes four commands at once and then one a second. A scan that comes sooner
waits its moment, and the page says so. What was chosen last is what the board does. A stop
never waits.

## From a plugged-in board to a device in the app

1. **The board shows up.** A board with Bluetooth is suggested when a proxy hears it. For
   the others, Home Assistant lists the serial ports of its machine and those of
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
   a name. From then on it is under **Other boards**, on the page of live results and in
   groups. It has no entities in Home Assistant yet.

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

1. A pass of the hardware check for each board, and the corrections that it brings.
2. A choice that has a Biscuit and boards share the work in one step. For now the boards
   share among themselves, and the Biscuit is started on its own page.
3. More functions of the boards, in the [order given there](transit.md#what-each-board-adds-in-order).
4. The Bluetooth gateway's firmware.
