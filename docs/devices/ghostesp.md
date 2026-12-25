# GhostESP: device design and research (DEV-02)

!!! info "Status: design, not yet implemented"
    Facts are from the upstream source at tag `v2.2.2` unless a row says
    otherwise. Nothing here has been run against hardware.

## 1. Summary

GhostESP is the best fit of all the boards researched. It has a command,
`wdstream`, that prints one complete record a line, for a program to read. Fields are named, network and device names are sent as hex, and the
stream announces its start, its state, its errors and its end. The Marauder has
no equivalent, which is why that adapter still cannot report what it hears.

**Recommendation:** build this adapter first, on `wdstream` alone.

## 2. Firmware and hardware

| Item | Value |
| --- | --- |
| Project | `GhostESP-Revival/GhostESP`, GPL-3.0 |
| Version researched | `v2.2.2`, the latest release (15 October) |
| Chips | ESP32, S2, S3, C3, C5, C6, P4 |
| 5 GHz | ESP32-C5 only |
| Bluetooth | BLE on all but the S2 |
| Serial | 115200 8N1 unless the build says otherwise; also USB Serial/JTAG on S3, C3, C5 and C6 |
| Line limits | 511 characters and 10 arguments a command |

The console is written for people: it echoes what is typed, redraws the line
with ANSI sequences and prints a prompt. The adapter ignores everything that
does not start with `WD:`.

## 3. The stream

| Line | Fields |
| --- | --- |
| `WD:BEGIN` | `type` (`wifi`, `ble`, `wifi_ble`), `interval`, `channel` |
| `WD:AP` | `ts`, `bssid`, `ssid_hex`, `rssi`, `ch`, `auth`, `hidden` |
| `WD:BLE` | `ts`, `mac`, `name_hex`, `rssi`, `type` (`adv`, `scan_rsp`), `mfg` |
| `WD:STATUS` | counts, channel, uptime; also the answer to `wdstream status` |
| `WD:ERROR` | `op` and `err`, or `error`, for example `already_running` |
| `WD:END` | `reason` |

`wdstream start` takes `-wifi`, `-ble`, `-i <ms>` (from 100) and
`-ch auto` or a list. Both radios at once need PSRAM and are refused on the P4.
At most 100 access points are returned for each channel scan.

**It is not silent.** The Wi-Fi scan is passive only on channels where the
country setting demands it, and active elsewhere: the board sends probe
requests. That is an ordinary scan, as any phone does, and is the same class as
`wifi.scan.ap` today, but the page must not call it undetectable.

## 4. Capabilities

| Capability | Command | Notes |
| --- | --- | --- |
| `wifi.scan.ap` | `wdstream start -wifi -ch auto` | Complete observation |
| `ble.scan` | `wdstream start -ble` | Without `type`: the filtered scans print text for people |
| stop | `wdstream stop` | Can take about 4 seconds |

Not offered, with the reason:

- `wifi.scan.sta`, `wifi.scan.all`: `scanall` prints a chart, and its format is
  not a contract.
- `wifi.sniff.beacon`, `wifi.sniff.probe`: `capture` writes PCAP to the SD card
  or a binary stream. Full frames are beyond what the platform collects.
- `gnss.read`: `gpsinfo` prints text whose fields were not established.
- `bt.classic.scan`: no such command.
- `remoteid.scan`: `aerialscan` exists; its output has to be captured first.
- 802.15.4: `capture -802154` writes PCAP. See [ESP32-C6 and H2](esp32-c6-h2.md).

## 5. Decoding

- `WD:AP` becomes `wifi_ap`: `bssid`, `ssid_hex` decoded as UTF-8 with
  replacement, `rssi`, `ch`, `auth`. An empty or hidden name becomes none.
- `WD:BLE` becomes `ble`: `mac`, `name_hex`, `rssi`, and `mfg` as raw detail.
- A line that lacks a field, repeats one, or carries a value out of range is
  dropped and counted, never raised.
- `WD:ERROR` becomes a fixed error code; its text is not passed on.
- Because the names are hex, a network name cannot forge a record. The same
  test the Biscuit parser has, a name that looks like a line, passes by design.

## 6. Identity and connection

- Identify with `version`, which prints the name, version and commit. A stream
  that is already running identifies the board too.
- On connecting: send an empty line, then `wdstream status`. If a stream from an
  earlier session is running, stop it first.
- Host access: the chosen serial device, and nothing else.
- Starting the stream makes the board drop its own access point and restore it
  at the end. The page has to say so, because the operator loses the board's own
  web page meanwhile.

## 7. Work

1. The adapter: encode, decode, identity, with a test sample written from the
   format strings in the source and labelled as such.
2. A real capture from the operator's board replaces that sample.

Attack functions (deauthentication, beacon and BLE spam, evil portal, karma,
DHCP starvation, SAE flood) are not mapped.

## 8. Accepted when

- Every command is asserted byte for byte, and nothing off the list can be sent.
- Every `WD:` line maps to the right event; echo, prompt and ANSI sequences are
  ignored; a hostile name in hex cannot change any other field.
- A stream interrupted at any point leaves the adapter able to start again.

## 9. Open questions

| Question | Settled by |
| --- | --- |
| Are records ever split by the echo or the prompt when both consoles are active? | A capture |
| Does BLE scanning send scan requests? `ble_start_scanning()` was not read | Source, during the build |
| In which release did `wdstream` first appear? | Source, during the build; sets the minimum version |
