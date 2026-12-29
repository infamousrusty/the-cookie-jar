# Biscuit BLE control protocol (reference)

This is the control/observation protocol the build uses to talk to a Biscuit
device. It is the Biscuit's **publicly documented 3rd-party integration
surface** — the same GATT protocol the official Biscuit Manager app uses — so
these commands are **confirmed**, not inferred. This supersedes the earlier
"UART command framing unverified" blocker: node control goes over BLE.

## Sources

- **CodeHedge Biscuit-Wiki** — the vendor's documentation:
  <https://codehedge.github.io/Biscuit-Wiki/>. The pages used here are the
  [Commands Reference](https://codehedge.github.io/Biscuit-Wiki/3rd-party-integration/commands.html),
  the [GATT Reference](https://codehedge.github.io/Biscuit-Wiki/3rd-party-integration/gatt-reference.html)
  and [Wardrive](https://codehedge.github.io/Biscuit-Wiki/3rd-party-integration/wardrive.html)
  (read on 2026-12-25).
- **nsmiller007/biscuit-ble-scanner** — an independent, MIT-licensed reference
  client that drives a Biscuit over BLE from Python using `bleak`:
  `https://github.com/nsmiller007/biscuit-ble-scanner`
  (`README.md`, `biscuit_scan.py`).
- **The published firmware v1.7.52** (the image for boards with one ESP32-C5),
  for what the vendor does not write down. It was read, not run. Everything
  that rests on it alone is marked "read from the firmware" below and **has not
  been seen from a device yet**.
- Project firmware analysis (`firmware/c5-eval/`) for the complementary
  inter-MCU UART telemetry frames.

## GATT

- Advertised **service UUID**: `4fafc201-1fb5-459e-8fcc-c5c9c331914b`
  (match on the UUID — the advertised local name is `Biscuit` on every device).

| Characteristic | UUID | Direction | Notes |
|---|---|---|---|
| Command | `beb5483e-36e1-4688-b7f5-ea07361b26a8` | write | send `CMD:` strings here |
| Response | `beb5483e-36e1-4688-b7f5-ea07361b26a9` | notify | **subscribe first** or nothing comes back |
| Status | `beb5483e-36e1-4688-b7f5-ea07361b26aa` | read | JSON health |
| Settings | `beb5483e-36e1-4688-b7f5-ea07361b26ab` | read/write/notify | JSON config |

Connection rules:

- **Subscribe to the Response characteristic before sending anything.**
- Shortly after subscribing the device may emit `TIME:REQUEST:`. Reply
  `TIME:SYNC:<ISO-8601 with offset>:` so scan timestamps are correct. The
  bridge also sends a time sync proactively on connect.
- **Only one BLE central may be connected at a time** — close the phone app (and
  don't run two bridges against one device).

## Commands

Grammar: `CMD:<command>:[param=value,...]` (line-delimited text). The commands
that listen:

| Command | Hears | Record |
|---|---|---|
| `CMD:scanap:` | Access points, 2.4 and 5 GHz | `DATA:AP:` |
| `CMD:scansta:` | Clients of the access points a scan found before; run `scanap` first | `DATA:STA:` |
| `CMD:scanall:` | Access points **and** clients | `DATA:AP:`, `DATA:STA:` |
| `CMD:sniffbeacon:` | Every single beacon | `DATA:BEACON:` |
| `CMD:sniffprobe:` | Devices looking for a network | `DATA:PROBE:` |
| `CMD:sniffdeauth:` | Deauthentication and disassociation frames | `DATA:DEAUTH:` |
| `CMD:sniffpinescan:` | Suspected Wi-Fi Pineapples | `DATA:PINE:` |
| `CMD:sniffpwn:` | Pwnagotchis | `DATA:PWN:` |
| `CMD:packetcount:` | How many frames of each kind | `DATA:STATS:` |
| `CMD:sniffbt:type=all` | Bluetooth, Low Energy and Classic | `DATA:BT:` |
| `CMD:sniffbt:type=<type>` | One kind of Bluetooth device, see below | `DATA:BT:` or its own |
| `CMD:sniffskim:` | Bluetooth modules found in card skimmers | `DATA:BT:` |
| `CMD:flockwardrive:` | Flock cameras | `DATA:FLOCK:` |
| `CMD:flocksig:require_oui=…,band=…,full_sweep=…` | Flock cameras by their fingerprint; experimental | `DATA:FLOCKSIG:` |
| `CMD:btflockwardrive:` | Bluetooth and Flock cameras | `DATA:BT:`, `DATA:FLOCK:` |
| `CMD:wardriveall:` | Access points on 2.4 and 5 GHz, Bluetooth, Flock cameras, Meta glasses | `DATA:AP:`, `DATA:BT:`, `DATA:FLOCK:`, `DATA:META:` |
| `CMD:wardrive:` | Access points, repeated until stopped (2.4 GHz only in the vendor's docs; a dual-band device also reported 5 GHz); no position | `DATA:AP:` |
| `CMD:stopscan:` | Stops the current scan | `RSP:stopscan:OK`, then `STATUS:1:Ready` |

The vendor documents the `sniffbt` types `all`, `airtag`, `flipper`, `flock`,
`axon` and `meshtastic`. Its feature pages describe finding other devices without
giving the command: the types `findmy`, `meta`, `nyanbox` and `biscuit` are read
from the firmware. So are `samsung` and `ibeacon`, which the vendor does not
describe at all. Firmware that does not know a type runs
the general scan (`all`) instead of refusing.

**On a board with one radio chip several commands are the same scan.** Firmware
v1.7.52 runs `flockwardrive`, `btflockwardrive` and the `sniffbt` types `flock`,
`meta` and `axon` as `wardriveall`, so each reports every access point and
Bluetooth device as well (read from the firmware). An Axon device then has the type
`AXON` in its `DATA:BT:` record, and the others have `BLE`. The table gives what the
vendor says of each.

**The Bluetooth scans are not silent.** Nearly all of them ask the devices that
they hear for a scan response, as a phone does. The one for iBeacons does not. The
combined scans do, since they include one (read from the firmware).

The whole set of commands, with how each is gated, is in the
[command catalogue](command-catalogue.md).

### One scan at a time

A Biscuit runs one scan. A new scan command replaces the running one, without an
error and without a separate stop (read from the firmware). `RSP:<command>:OK`
only says that the command was accepted. `RSP:<command>:ERROR`, with a reason after
a colon or a comma, says that it was not: the app then takes it that nothing is
known of what the Biscuit runs.

To hear more than one thing there are the combined scans in the table. The
vendor says that on a board with one radio chip they may be less thorough than
on the Pro and Ultra, which have two. What no single scan hears, the app listens
for in turns
([ADR-0035](architecture/decisions/0035-listen-for-several-things-in-turns.md)).

## Records

Band labelling: channels in 32–196 are treated as 5 GHz, otherwise 2.4 GHz. The reference
client ends at 177, before the channels at 5.9 GHz. A line of more than 512 characters, or
a signal outside −120 to 20 dBm, is not accepted.

The upload receiver reads a recording of these lines, and keeps those of its records that
are about networks, beacons and cameras
([which these are](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#what-a-file-may-be)).
A table of lines, `tests/fixtures/device_lines.v1.json`, says what each of the two makes
of them.

### Documented by the vendor

| Record | Parsed as |
|---|---|
| `DATA:AP:SSID,BSSID,Channel,RSSI,Security` | `APObservation` |
| `DATA:BEACON:SSID,BSSID,Channel,RSSI,Security` | `APObservation`, marked as a beacon |
| `DATA:STA:Station,BSSID,Channel,RSSI` | `STAObservation` |
| `DATA:PROBE:Client,SSID,Channel,RSSI` | `ProbeObservation` |
| `DATA:DEAUTH:Source,Destination,BSSID,Channel,RSSI,Type` | `DisconnectObservation` |
| `DATA:PWN:Name,MAC,Channel,RSSI,Identity,Captures` | `Detection` |
| `DATA:PINE:SSID,MAC,Channel,RSSI,Reason` | `Detection` |
| `DATA:FLOCK:MAC,Name,RSSI,Serial,Method[,Radio]` | `Detection` |
| `DATA:FLOCKSIG:MAC,RSSI,Channel,Method,FY1` | `Detection` |
| `DATA:BT:Name,MAC,RSSI,Type[,PayloadHex][,SF=XX]` | `BTObservation`; the `SF` hint is not used |
| `DATA:STATS:Beacons,Probes,Deauths,Data,EAPOL,MinRSSI,MaxRSSI` | `FrameCounts` |

- **PROBE.** An empty SSID asks for any network. A name says that the device
  has been on a network of that name, so the record says something about where
  its owner has been.
- **DEAUTH.** `Type` is `deauth` or `disassoc`. A broadcast destination means
  that everybody on the network was told to leave. The source is what the frame
  claims, and an attacker claims to be the access point.
- **PINE.** `Reason` is `SUSP_OUI` (the manufacturer's prefix of the address),
  `TAG+SUSP_CAP` (unusual settings) or `OTHER`. The vendor says that a hit does
  not guarantee that the device is a Pineapple: it is a lead.
- **FLOCK.** `Method` says how it was told: `MFR` by the manufacturer's data it
  announces, the strongest; `NAME` and `WPROBE` with high confidence; `SNAME` as a
  suspicion; `OUI`, `SOUI`, `COUI`, `WADDR1` and `WADDR2` by the manufacturer's
  prefix alone, which the vendor calls a lead to inspect and not a confirmed
  camera. `Radio` is `WIFI`, `BLE` or `UNKNOWN`.
- **FLOCKSIG.** `WIE4` is the exact fingerprint with a known prefix, `WIEC` the
  fingerprint without one, which is experimental.
- **STATS.** Every five seconds, counted since the scan began.

### Read from the firmware, not seen from a device yet

The vendor describes these scans, except the one for iBeacons, and not their
records. A device may print something else.

| Record | Parsed as |
|---|---|
| `DATA:FINDMY:MAC,RSSI,Kind,1` | `BTObservation` of that kind |
| `DATA:IBEACON:MAC,RSSI,UUID,Major,Minor,TxPower,Count` | `BTObservation`; the UUID, major and minor are for the live list only |
| `DATA:META:MAC,Name,RSSI,CompanyId,Method` | `Detection` |
| `DATA:NYANBOX:MAC,Name,RSSI,Level,Version,Rank,Match,Unlocked` | `Detection` |
| `DATA:BISCUIT:MAC,Name,RSSI,Method,Board` | `Detection` |
| `DATA:NODEAP:SSID,BSSID,Channel,RSSI,Security,NodeMAC` | Not by the app; the upload receiver keeps it like `AP`, with the node's address |
| `DATA:NODEBT:Name,MAC,RSSI,Type,NodeMAC[,SF=XX]` | Not by the app; the upload receiver keeps it like `BT`, with the node's address |

The last two are what a node of the Biscuit's mesh heard and the hub passed on. `Kind` is `AIRTAG`, `FMNA` (another device on Apple's network) or `DULT` (the
standard for trackers of several makers). All but the first three fields of
`NYANBOX` are empty or `-1` when only a part of its announcement was heard. `Method`
in `BISCUIT` is `MODEL` when it announced which board it is. `NAME`, `SNAME` and
`UUID` go by its name or by a service identifier that other ESP32 devices use too:
those are possible Biscuits.

### Other lines

| Line | Meaning | Parsed as |
|---|---|---|
| `RSP:<cmd>:<result>` | Command acknowledgement | `RspFrame` |
| `STATUS:<code>:<text>` | Device status | `StatusFrame` |
| `ERROR:<text>` | Device error | `ErrorFrame` |
| `TIME:REQUEST:` | Device asks host for time | `TimeRequest` |

## What this build maps

Home Assistant and the app's interface issue high-level commands that the bridge
translates to the confirmed `CMD:` strings. These are the short names for
scanning:

| HA command | Biscuit CMD |
|---|---|
| `start_wifi_scan` (`mode=ap`) | `CMD:scanap:` |
| `start_wifi_scan` (`mode=sta`) | `CMD:scansta:` |
| `start_wifi_scan` (`mode=all`) | `CMD:scanall:` |
| `start_bt_scan` (`type`, `all` when left out) | `CMD:sniffbt:type=<type>` |
| `stop_scan` | `CMD:stopscan:` |

`run` sends any other entry of the [command catalogue](command-catalogue.md) by
its key. That includes attack commands, which are off by default and gated
([what the commands can do](command-catalogue.md#what-the-commands-can-do)).

## Deliberately NOT mapped (no guessing)

- **Mesh Recon** (802.15.4: Zigbee, Thread, Matter) and **Foxhunt**. The vendor
  describes both features, and not their commands. The firmware has them, but
  how to start them and what they print has not been worked out here. Meshtastic
  radios are found over Bluetooth.
- **Drone detection** (Remote ID, over Wi-Fi and Bluetooth). The vendor describes
  the feature and not its command. The firmware has `dronedetect` and prints
  `DATA:DRONE2:`; the layout of that record has not been worked out here. It carries
  positions, the operator's among them, so it needs a decision of its own.
- **Firmware update** (`CMD:ota:…`): see the
  [command catalogue](command-catalogue.md#not-yet-exposed-firmware-update-ota).
- **`DATA:CHANACT:`** (`channelanalyze`) and **`DATA:PKTMON:`** (`packetmonitor`,
  read from the firmware). The commands are in the catalogue, but their records
  are not read.
