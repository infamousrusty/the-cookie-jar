# Evil-M5: device design and research (DEV-04)

!!! info "Status: can be added in the app, never run against a board"
    The code is `bridge/biscuit_bridge/adapters/evil_m5.py`. How to
    add a board is on the page of [commands](commands.md#from-a-plugged-in-board-to-a-device-in-the-app).
    Facts are from the upstream `main` branch at v2.0.0 (21 December 2026).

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
identified. `detail_ssid` has everything, the address included, so the adapter asks
for each network by its number until there is no further one, and does not need
`scan_results`. The text format of that answer is what we depend on.

!!! warning "What else the console does"
    It has no login. It also starts attack modules by name and prints captured
    credentials (`check_credentials`). The adapter must never send these, and
    must not run a command it did not build from the list below.

## 4. Capabilities

| Capability | Commands | Notes |
| --- | --- | --- |
| `wifi.scan.ap` | `json on`, `state`, `scan_wifi`, `state` until the menu is back, `json off`, then `detail_ssid 0`, `1` and so on | One scan for each request |
| stop | `home`, `json off` | `home` only during a scan of ours |

Not offered: BLE (no command found), Remote ID (`drone list` prints text; a
candidate once captured), GNSS (`gps_status` reports the receiver's state and
raw data; its fields need a capture), stations, and every attack module.

## 5. Decoding

- Of the JSON only one field is read: whether the device is at its menu.
- **Names are printed as they were received**, so one can hold a line break and forge
  lines. An answer counts only when its lines are exactly the expected ones, in their
  order. A forged one always leaves lines over, and that network is dropped.
- Lines in brackets such as `[NAV]` and `[CFG]` are ignored.

## 6. Identity and connection

- Identify with `json off` and `version`. In JSON the answer does not name the
  firmware. Version 1 is recognised and offers nothing.
- `scan_wifi` shows the scan on the screen and returns to the menu by itself. The
  adapter reports `in_use` when `state` shows that someone is working on the device,
  and leaves it alone.
- Host access: the chosen serial device, and nothing else.

## 7. Accepted when

- Commands are asserted byte for byte, and no other command can be sent.
- An answer with a line too many or too few yields nothing.
- A device in use is left alone.

## 8. Open questions

| Question | Settled by |
| --- | --- |
| Does a real device answer as its source says? | A capture |
| Would upstream add the address to `scan_results`? | A small upstream proposal; it would halve this adapter |

Settled from the source: the texts of `version` and `detail_ssid`, and that
`scan_wifi` ends without a key press.
