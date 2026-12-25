# Evil-M5: device design and research (DEV-04)

!!! info "Status: design, not yet implemented"
    Facts are from the upstream `main` branch on 24 December 2026, three days
    after the release of v2.0.0. Nothing here has been run against hardware.

## 1. Summary

Version 2 is a rewrite, and it brought a real serial console. After `json on`
several commands answer with one line of JSON, the last Wi-Fi scan among them.
That is enough for a small adapter. The project's strongest feature,
wardriving, writes to the SD card and only prints totals.

**Recommendation:** a small adapter for the Wi-Fi scan, after GhostESP, and file
import for wardriving. Wait for a 2.0.x or two first: the console is days old.

## 2. Firmware and hardware

| Item | Value |
| --- | --- |
| Project | `7h30th3r0n3/Evil-M5Project`, MIT, with two copyleft sub-GHz files |
| Version | v2.0.0 (21 December 2026) |
| Boards | Cardputer (recommended), Core2, CoreS3, Fire, StickC Plus and Plus2, StickS3, AtomS3R, Tab5; CYD, T-Deck, T-LoRa Pager, AWOK Dual |
| Line limit | About 158 characters a command |

The recon workplan left this firmware's control interface "unverified", to be
settled by its spike S4. Reading the source of v2 settles it: there is one, and
section 3 describes it.

## 3. The console

| Command | Answer after `json on` |
| --- | --- |
| `version` | `fw`, `year` |
| `sysinfo` | Board, memory, uptime, Wi-Fi, SD |
| `state` | Whether a module or the menu is active, and which |
| `scan_results` | A list of up to 30 networks: `i`, `ssid`, `rssi`, `ch` |
| `detail_ssid <i>` | Text: name, channel, security, signal, **address** |
| `wdstat` | Text: wardriving totals |

The scan list has **no address**. An observation without one cannot be
identified, so each network needs a `detail_ssid` call after the scan, matched
by its index, and its text format becomes part of what we depend on.

!!! warning "What else the console does"
    It has no login. It also starts attack modules by name and prints captured
    credentials (`check_credentials`). The adapter must never send these, and
    must not run a command it did not build from the list below.

## 4. Capabilities

| Capability | Commands | Notes |
| --- | --- | --- |
| `device.info` | `json on`, `version`, `sysinfo` | |
| `wifi.scan.ap` | `scan_wifi`, wait for `state`, `scan_results`, then `detail_ssid` for each | Up to 30 networks a scan |

Not offered: BLE (no command found), Remote ID (`drone list` prints text; a
candidate once captured), GNSS (`gps_status` reports the receiver's state and
raw data; its fields need a capture), stations, and every attack module.

## 5. Decoding

- JSON lines are parsed with a size limit and rebuilt field by field.
- A network counts only when its list entry and its detail agree on name and
  channel; otherwise it is dropped. A second scan in between would otherwise
  mix two networks into one.
- Lines in brackets such as `[NAV]` and `[CFG]` are ignored.

## 6. Identity and connection

- Identify with `json on` and `version`; the `fw` value names the firmware.
- `scan_wifi` starts a module on the screen. The adapter sends `home` when done
  so the device is left at its menu, and reports "in use" when `state` shows
  that someone is working on it.
- Host access: the chosen serial device, and nothing else.

## 7. Accepted when

- Commands are asserted byte for byte, and no other command can be sent.
- A list and details that disagree yield nothing.
- A device in use is left alone.

## 8. Open questions

| Question | Settled by |
| --- | --- |
| The exact `fw` text and the `detail_ssid` format | A capture |
| Does `scan_wifi` finish without a key press? | A capture |
| Would upstream add the address to `scan_results`? | A small upstream proposal; it would halve this adapter |
