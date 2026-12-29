# ESP32 Marauder — device design and research (DEV-01)

!!! info "Status: design, not yet implemented"
    This document is the up-front design and hardware/software research for the
    first managed serial board on the platform (board track **DEV-01**). It
    defines the adapter, transport, registry entry, capability mapping and the
    passive/intrusive work-package split **before** code is written, so the
    scope and the hardware dependency are agreed first. No Marauder adapter
    ships until the implementation PR that follows this design. Facts about the
    firmware are taken from the upstream source at the version stated below;
    anything that depends on observed serial output is flagged as such.

## 1. Scope and intent

The Marauder is the platform's reference **managed serial board**: the first
device driven over the [serial transport](../contracts/README.md) (merged in
DEV-00, `#105`) rather than over the BLE proxy that the Biscuit uses. It is also
the first board to carry **intrusive (attack-class)** capabilities, so it
exercises the full interlock, attestation, audit and MQTT-refusal posture of
[ADR-0021](../architecture/decisions/0021-adapter-architecture-and-offensive-policy.md)
and [ADR-0005](../architecture/decisions/0005-attack-command-gating.md) end to
end for the first time.

DEV-01 delivers, as one board PR:

1. A pure `MarauderAdapter` (identify, declare capabilities, encode, decode).
2. A registry entry and locator strategy for the device.
3. The **WP-A passive** capability surface, then **WP-B intrusive** behind the
   interlocks — the same two-stage split used across the programme.
4. This document plus operator notes under `docs/devices/`.

It does **not** deliver the survey engine, WiGLE/GeoJSON export or live
persistence; those are separate programme PRs and are only cross-referenced
here where the Marauder feeds them.

## 2. Firmware baseline

| Item | Value | Source |
| --- | --- | --- |
| Firmware | ESP32 Marauder (`justcallmekoko/ESP32Marauder`) | upstream repo |
| Version researched | `MARAUDER_VERSION = "v1.22.0"` | `esp32_marauder/configs.h` |
| Licence | GPL-3.0 | upstream repo |
| Control surface | Line-oriented serial CLI | `esp32_marauder/CommandLine.{h,cpp}` |
| Default serial speed | 115200 8N1 (set in the Arduino sketch, not `configs.h`) | upstream (to re-confirm against hardware, §7) |

The CLI command tokens used by the capability mapping below are taken verbatim
from `CommandLine.h` at v1.22.0.

## 3. Hardware matrix

The firmware targets roughly two dozen boards. They differ in radios, display,
GPS and — critically for the transport — USB-to-serial bridge. The platform
treats them as one logical device type; the locator strategy (§5) absorbs the
differences.

| Class | Representative boards | SoC / radios | USB-serial bridge | Notes |
| --- | --- | --- | --- | --- |
| Reference dual-screen | ESP32 Marauder v4/v6, "Marauder Mini" | ESP32-WROOM (2.4 GHz Wi-Fi + BT classic + BLE) | CP2102 / CP2104 | Stable `by-id` serial; the baseline target |
| Flipper add-ons | Flipper Zero Wi-Fi Dev Board, Marauder-flashed companions | ESP32-S2/S3 | native USB-CDC or CH340 | Some clones expose **no serial number** |
| Handheld / M5 | M5StickC, M5Cardputer, CYD variants | ESP32 / ESP32-S3 | CH340 / CH9102 | Display-first; CLI still over USB serial |
| Dual-band (new) | Xiao ESP32-C5, C5-based boards | ESP32-C5 (2.4 GHz **and** 5 GHz Wi-Fi) | native USB-CDC | 5 GHz channel set differs; see §6 channel caveat |

**Radio reality that shapes the capability set:**

- 2.4 GHz Wi-Fi monitor/inject is universal.
- 5 GHz is only on the C5-class boards; a scan on a 2.4 GHz-only board simply
  never reports 5 GHz APs. The adapter does not advertise a band; the observed
  channel in each record carries that information.
- **Bluetooth Classic (BR/EDR)** is present on WROOM-class ESP32 but **absent**
  on the C-series (C3/C5/C6) and S2. `bt.classic.scan` is therefore a
  per-board capability, not a Marauder-wide one (§6).

## 4. Serial interface — the central design finding

This is the most consequential difference from the Biscuit and the reason
DEV-01 is designed before it is built.

- The Marauder CLI is **human-readable text**, line-delimited at 115200. You
  send a command line (e.g. `scanall`, `sniffbeacon`, `attack -t deauth`) and
  the device streams back free-form text until `stopscan`.
- There is a `--machine` argument token in the firmware, and a handful of
  **administrative** commands emit a structured, prefixed line
  (`protocolinfo`, `sdstream`, SPIFFS backup/restore). **Scan output does not
  have a stable, documented machine grammar upstream.** A JSON streaming mode
  (`@J {...}` lines) exists only in third-party forks, not in the official
  firmware at v1.22.0.

**Consequence for `decode()`:** encoding commands is well-grounded from the
source, but faithfully parsing scan results means parsing the device's
human-readable columns, which are not a published contract and have drifted
between firmware versions. A correct, regression-safe decoder therefore
**requires a recorded corpus of real-hardware Marauder transcripts** (the
Marauder instance of programme spike **S1**). Building a decoder against guessed
formats would violate the "never fabricate capabilities/compatibility" standard
and would silently mis-map fields.

**Design decision (to confirm with the owner, §9):** split the implementation
so that the hardware dependency is isolated.

- **Encode is built now**, from the firmware source: it is deterministic and
  testable without hardware (byte-for-byte assertions on the emitted command
  line, exactly as the Biscuit adapter's encode tests work).
- **Decode is built against a transcript corpus.** Until real captures exist
  the adapter can ship encode-only with a decoder that recognises only the
  lines whose format is stable and documented (command acknowledgement, error,
  `stopscan` boundary) and treats everything else as an opaque
  `status`/`telemetry` passthrough rather than inventing observation fields.
  The field-level observation decoder lands when the S1 captures do, in the
  same or a follow-up PR, clearly labelled.

This keeps shipped behaviour honest: the platform never claims a structured
Wi-Fi/BLE observation from a Marauder line it has not actually been shown.

## 5. Transport and device identity

- **Transport:** the DEV-00 `SerialTransport` (`bridge/biscuit_bridge/transports/serial.py`).
  Opens exclusively (`TIOCEXCL`, ADR-P15), reconnects with capped backoff,
  runs pyserial off the event loop via `asyncio.to_thread`.
- **Locator:** prefer `/dev/serial/by-id/*` (stable across reboots and USB
  renumbering). CP210x and CH9102 expose a serial number, so `by-id` is stable.
  **CH340 clones frequently expose no serial number**, so for those the locator
  falls back to `/dev/serial/by-path/*` (stable per physical USB port). The
  registry entry records the resolved locator; raw `/dev/ttyUSB*` is never used
  because it renumbers.
- **Identity / `identify`:** from v1.17.0 on the adapter asks
  `protocolinfo --machine cookiejar`, which answers with one `@MARAUDER:` record and
  does nothing else. The word in it shows that the answer is to our own question. An
  earlier version of this design said that there is no such query; that was wrong.
  Older firmware is identified from its **boot banner**, as whole lines, parsing the
  `v<major>.<minor>.<patch>` string into `FirmwareInfo(adapter="marauder", ...)`.
  If neither is seen within the identify window, identity stays `None` and the
  session supervisor retries — it never guesses.

## 6. Capability mapping

Mapping from the platform's **frozen** capability ids
(`bridge/biscuit_bridge/platform/capabilities.py`) to Marauder CLI commands.
Only capabilities with a real Marauder command are offered; the Marauder's
Wi-Fi scanner has **no AP-only / STA-only split** (unlike the Biscuit), so
`wifi.scan.ap` / `wifi.scan.sta` are **not** offered by this adapter.

| Capability id | Class | Marauder command | Work package | Notes |
| --- | --- | --- | --- | --- |
| `device.info` | passive | `protocolinfo --machine` / boot banner | WP-A | identity only; read-only |
| `wifi.scan.all` | passive | `scanall` | WP-A | AP+STA together |
| `wifi.sniff.beacon` | passive | `sniffbeacon` | WP-A | |
| `wifi.sniff.probe` | passive | `sniffprobe` | WP-A | |
| `ble.scan` (`type`) | passive | `sniffbt` | WP-A | BLE; `type` constrains the device filter |
| `bt.classic.scan` (`type`) | passive | `sniffbt` | WP-A | **WROOM-class only**; absent on C-series/S2 — per-board, not advertised on boards without BR/EDR |
| `remoteid.scan` | passive | `remoteid` | WP-A | drone Remote ID |
| `gnss.read` | passive | `gpsdata` / `nmea` | WP-A | only on GPS-equipped boards |
| `net.port.scan` (`target`,`ports`) | active | `portscan` | WP-A* | active but non-attack; still declared-owned-target only |
| `wifi.attack.deauth` (`target`) | intrusive | `attack -t deauth` | **WP-B** | interlocks + attestation + audit; MQTT-refused |

`*` `net.port.scan` is **active** class, not passive: it transmits to a named
host. It is offered in WP-A but, like all active/intrusive work, is restricted
to an operator-declared owned target and audited.

### Implementation note (DEV-01 adapter, revises the rows above)

Reading `CommandLine.cpp` at v1.22.0 while implementing the adapter refined the
mapping. The WP-A adapter offers **`wifi.scan.all`, `wifi.sniff.beacon`,
`wifi.sniff.probe`, `ble.scan`, `remoteid.scan`, `gnss.read`** and nothing else;
three rows above do **not** map cleanly and are deliberately not offered:

- **`net.port.scan`** — the Marauder `portscan` takes an *index* into the
  device's own discovered host list (`-t <i> -a`) or a service name
  (`-s <SSH|HTTP|…>`); it cannot accept an arbitrary `(target, ports)`, so it
  cannot honour the capability contract. Deferred.
- **`bt.classic.scan`** — `sniffbt` is BLE-oriented and exposes no distinct
  BR/EDR classic scan; there is no separate command to offer. Deferred.
- **`wifi.attack.deauth`** — WP-B (gated, a later PR) and additionally
  *interactive*: Marauder deauth requires a prior `select` of a scanned target
  (`attack -t deauth` errors without `filterActive()` unless a manual `-s`
  source is given), which the one-shot `(target)` capability does not model. It
  needs its own design before it is offered.

`device.info` is not an encodable capability either: the session asks for the
identity by itself (§5). `ble.scan`'s `type` is validated against the firmware's
own filter set (`airtag`, `ibeacon`, `flipper`, `flock`, `meta`); an absent
type runs the general scan.

**Marauder commands deliberately NOT mapped in DEV-01** (no frozen capability,
or belong to another programme PR): `wardrive`/`wardrivepoi` (survey engine,
PR-07), `evilportal`/`karma`/`blespam`/`findmy`/`spoofat` (further attack
surface — separate owner decision and WP), `sniffdeauth`/`sniffpmkid`/`sniffpwn`
(detection streams — candidate future passive ids), `arpscan`/`pingscan`/`mactrack`
(active LAN recon — candidate future active ids), `csimotion`, `foxhunt`,
`geofence`. Adding any of these is a new frozen capability id under the existing
scheme and its own WP; none is smuggled in here.

## 7. Work-package split

Following the programme's WP-A / WP-B model and the owner's D1 decision (attacks
are supported, behind the three interlocks):

**WP-A — passive + active-recon surface.** Everything in §6 except
`wifi.attack.deauth`. These are offered as soon as the device is bound. Active
`net.port.scan` still requires a declared-owned target and is audited.

**WP-B — intrusive surface (`wifi.attack.deauth`).** Absent from the device's
**offered** set until all three interlocks pass:

1. Terms accepted (fail-closed ledger, `#78`).
2. Attacks enabled.
3. Operator own-equipment attestation recorded (timestamped, versioned,
   ADR-P15).

and additionally:

- `confirm=true` on the dispatch (the dispatcher already enforces this).
- **Refused over MQTT** — `attack_not_accepted_over_mqtt` — intrusive commands
  may only originate from the authenticated interface, never the broker.
- Every arming and every dispatch is audited.

The dispatcher built in DEV-00 (`#104`) already encodes this ordering; the
Marauder adapter simply declares `wifi.attack.deauth` at the right class and
relies on the gate. **Honest caveat (ADR-P15, carried verbatim):** software
cannot verify target ownership — enforcement is accountability (attestation +
interlocks + audit + MQTT refusal), not a guarantee of lawful use.

## 8. Adapter shape

Mirrors the Biscuit adapter (`bridge/biscuit_bridge/adapters/biscuit.py`): a
pure translator, no I/O, no clock, no logging of line content.

- `ADAPTER_NAME = "marauder"`.
- `declared_capabilities()` → the WP-A set above, plus `bt.classic.scan` only
  when the identified board has BR/EDR, plus `wifi.attack.deauth` surfaced only
  through the dispatcher's interlock gate.
- `encode(capability, args)` → the exact CLI command line (no terminator added
  beyond the device's expected newline), validated against an allow-list of
  commands and arguments. Unknown capability → `CommandError("not_offered")`;
  bad argument → `malformed_args` / `bad_value`, never a raw passthrough.
- `decode(line, ctx)` → see §4: stable lines mapped to `command_ack` / `error`
  / `status`; observation decoding gated on the S1 corpus. Trust-boundary
  failures return `[]`, never raise.
- Command/argument length and control-character limits enforced at the adapter
  boundary (transport-layer safety, ADR-P15).

## 9. Open questions and spikes

| Ref | Question | Needed for |
| --- | --- | --- |
| **S1 (Marauder)** | Recorded real-hardware transcript corpus for `scanall`, `sniffbeacon`, `sniffprobe`, `sniffbt`, boot banner, and an `attack` ack, at v1.22.0 | Field-level `decode()`; version-drift regression tests |
| Q1 | Confirm the default baud and whether `--machine` changes **scan** output on current hardware | Transport config; possible structured decode |
| Q2 | Owner decision: ship **encode-only** first (decode follows S1), or hold the whole adapter until captures exist | PR sequencing |
| Q3 | Which boards the owner actually runs (WROOM vs C5 vs CH340 clones) | `bt.classic.scan` advertisement; locator defaults |
| Q4 | Whether the extra attack commands (evilportal, blespam, …) are in scope for a later Marauder WP | Future capability ids |

## 10. Acceptance (for the implementation PR)

- Encode: byte-exact command line asserted for every offered capability, with no
  hardware.
- Decode: every line type in the committed transcript corpus maps to the
  correct contract event; unknown lines pass through as opaque status, never as
  fabricated observations.
- Intrusive path: `wifi.attack.deauth` absent from the offered set until the
  three interlocks pass; refused over MQTT; arming and dispatch audited.
- Gates: `ruff`, `mypy`, `bandit`, `pytest --cov`, schema export check, ADR
  check, `mkdocs build --strict`, gitleaks — all green.
- No change to shipped Biscuit behaviour.
