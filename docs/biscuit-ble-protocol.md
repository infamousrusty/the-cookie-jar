# Biscuit BLE control protocol (reference)

This is the control/observation protocol the build uses to talk to a Biscuit
device. It is the Biscuit's **publicly documented 3rd-party integration
surface** — the same GATT protocol the official Biscuit Manager app uses — so
these commands are **confirmed**, not inferred. This supersedes the earlier
"UART command framing unverified" blocker: node control goes over BLE.

## Sources

- **CodeHedge Biscuit-Wiki** — the vendor's documentation and 3rd-party
  integration pages: `https://codehedge.github.io/Biscuit-Wiki/`
  (Commands Reference, Devices: DIY/Node, Wardrive integration).
- **nsmiller007/biscuit-ble-scanner** — an independent, MIT-licensed reference
  client that drives a Biscuit over BLE from Python using `bleak`:
  `https://github.com/nsmiller007/biscuit-ble-scanner`
  (`README.md`, `biscuit_scan.py`). The UUIDs, command strings and record
  formats below are taken verbatim from these.
- Project firmware analysis (`firmware/c5-eval/`) for the complementary
  inter-MCU UART telemetry frames.

> The command set below is the core this build started with. The wiki's
> Commands Reference and Wardrive Integration pages document more commands and
> records; [the command catalogue](command-catalogue.md) has those the app
> offers. We do **not** guess any.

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

Grammar: `CMD:<command>:[param=value,...]` (line-delimited text).

| Command | Purpose | Emits |
|---|---|---|
| `CMD:scanap:` | Wi-Fi AP scan (dual-band 2.4/5 GHz) | `DATA:AP:SSID,BSSID,Channel,RSSI,Security` |
| `CMD:scanall:` | Wi-Fi APs **and** stations | `DATA:AP:...` and `DATA:STA:...` |
| `CMD:sniffbt:type=all` | Bluetooth scan (BLE + Classic) | `DATA:BT:Name,MAC,RSSI,Type[,PayloadHex][,SF=XX]` |
| `CMD:wardrive:` | Wi-Fi APs, repeated until stopped (2.4 GHz only in the vendor's docs; a dual-band device also reported 5 GHz) | `DATA:AP:...`, without any position |
| `CMD:stopscan:` | Stop the current scan | `RSP:stopscan:OK`, then `STATUS:1:Ready` |

Band labelling: channels in 32–177 are treated as 5 GHz, otherwise 2.4 GHz
(matches the reference client).

## Response line prefixes

| Prefix | Meaning | Parsed as |
|---|---|---|
| `DATA:AP:` | Wi-Fi AP record | `APObservation` |
| `DATA:STA:Station,BSSID,Channel,RSSI` | Wi-Fi station heard with an access point (the vendor's layout, confirmed on a device) | `STAObservation` |
| `DATA:BT:` | Bluetooth device record | `BTObservation` (optional PayloadHex) |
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
| `start_wifi_scan` (`mode=all`) | `CMD:scanall:` |
| `start_bt_scan` | `CMD:sniffbt:type=all` |
| `stop_scan` | `CMD:stopscan:` |

Every other documented command is run by its key in the
[command catalogue](command-catalogue.md). That includes attack commands, which
are off by default and gated
([what the commands can do](command-catalogue.md#what-the-commands-can-do)).

## Deliberately NOT mapped (no guessing)

The firmware carries more capability than its documented commands expose:
GPS/GPX logging and 802.15.4 (Zigbee/Thread) scanning. The bridge sends nothing
for them until a documented, confirmed command exists for each. BLE and Classic
(including Meshtastic/Axon-classified) devices are still observed via
`sniffbt:type=all`; Wi-Fi covers both bands via `scanap`/`scanall`.
