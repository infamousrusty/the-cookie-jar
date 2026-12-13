# Device onboarding — claim by serial

How a Biscuit is added to the Home Assistant integration. The model is
**claim-based** (the owner's chosen best-practice / defence-in-depth path): a
user cannot add just any in-range Biscuit — they must know and enter details
from the device, which are **verified against the device over GATT** before
setup completes. Two factors are used: the **firmware version** (always) and the
**serial** (unless the device has none and the user opts into claim-by-MAC).

## Why claim-by-serial

Biscuits advertise over BLE and are therefore discoverable by any HA Bluetooth
proxy or adapter in range. Discovery alone (click-to-add) would let a user add a
neighbour's Biscuit. To prevent that, onboarding requires the serial as a claim
secret.

Identifiers and factors involved:

- **BLE MAC** — always visible by nature of the radio. Used as the stable
  per-endpoint identifier (HA `unique_id`) and surfaced for identification.
- **Firmware version** — exposed over GATT (the Biscuit app shows it, e.g.
  `v1.7.52`). **Always required and verified.** It is a second factor that works
  even when the serial is weak or absent, though it is not device-unique.
- **Serial number** — exposed over GATT once connected. The per-device claim
  secret where present. It isn't known before connecting (and some DIY units
  have none — the app shows `Not provisioned`), so it can't gate *discovery*; it
  gates *completion of setup*. Surfaced as the HA device serial, redacted in
  diagnostics.

## The flow

```mermaid
flowchart TD
    F["Flash the node<br/>(respective flashing tool)"] --> A["Add in the Biscuit app<br/>→ read FIRMWARE + SERIAL (+ MAC)"]
    A --> D["Disconnect the app<br/>(one BLE central at a time)"]
    D --> DISC["HA discovers the Biscuit<br/>via proxy/adapter"]
    DISC --> ENTER["Config flow: enter FIRMWARE,<br/>and SERIAL or tick 'claim by MAC'"]
    ENTER --> CONN["HA connects + reads<br/>firmware (+ serial) over GATT"]
    CONN --> FW{"firmware matches?"}
    FW -- "no / unreadable" --> FWERR["Refuse: firmware_mismatch<br/>/ firmware_unavailable"]
    FW -- "yes" --> MACQ{"claim by MAC?"}
    MACQ -- "yes" --> OK["Create device<br/>(unique_id = BLE MAC)"]
    MACQ -- "no" --> SER{"serial matches?"}
    SER -- "yes" --> OK
    SER -- "no / unreadable" --> SERR["Refuse: serial_mismatch<br/>/ serial_unavailable"]
    CONN -- "cannot connect" --> CC["Refuse: cannot_connect<br/>(retry)"]
```

Prerequisites (documented in the [quick start](quickstart.md)): flash the node;
add it in the Biscuit app to read the firmware version and serial; disconnect
the app.

## Verification is fail-closed

Setup completes **only** when the device-reported values match what the user
entered. The **firmware version is always required and verified**. The serial is
verified too, unless the user explicitly ticks **claim by MAC** for a device
with no real serial. If the integration cannot connect, or the device exposes no
readable value for a required factor, setup is **refused** — it never falls back
to adding an unverified device. Matching is case- and whitespace-insensitive,
and a leading `v` on the firmware is ignored (`core/onboarding.py:
serials_match` / `versions_match`).

## Where the serial is read — NEEDS HARDWARE CONFIRMATION

> **Open item / buildability note.** The public Biscuit BLE protocol
> ([biscuit-ble-protocol.md](biscuit-ble-protocol.md)) and the reference client
> document a **Status** characteristic (`…26aa`, read, "JSON health") and a
> **Settings** characteristic (`…26ab`, read, "JSON config"), but **do not fix
> the fields that carry the serial or firmware version**. `async_probe_device`
> (coordinator.py) therefore, in order:
>
> 1. reads **Status**, parses JSON, and looks for the serial and firmware under
>    candidate keys (`serial`/`sn`/…; `firmware`/`fw`/`version`/…,
>    case-insensitive, one level of nesting) —
>    `core/onboarding.py: SERIAL_KEY_CANDIDATES` / `FIRMWARE_KEY_CANDIDATES`;
> 2. falls back to **Settings** the same way;
> 3. falls back to the standard **Device Information Service**: Serial Number
>    String (`0x2A25`), Firmware Revision (`0x2A26`), Software Revision
>    (`0x2A28`).
>
> This must be **confirmed against real hardware** and then pinned to the exact
> characteristic + field. Until confirmed, a wrong source means a valid value
> won't verify (onboarding is blocked, not bypassed — safe but inconvenient).
> This is the only step not fully grounded in the confirmed protocol; everything
> else follows HA's config-flow and Bluetooth model.

## DIY Biscuits without a factory serial

Confirmed on hardware: a DIY XIAO ESP32-C5 ("Xiao Biscuit" / "Cookie C5") shows
**Serial Number: `Not provisioned`** and **Firmware: `v1.7.52`** in the Biscuit
app. Serials are **not** self-assigned. Two supported ways to claim such a
device:

1. **Enter `Not provisioned` as the serial** — if the device actually broadcasts
   that literal string, it is verified like any other serial. Note this is the
   same for every unprovisioned device, so it is not a device-unique secret; the
   firmware factor and the MAC (the real endpoint identity) carry the weight.
2. **Tick "claim by MAC"** — serial verification is skipped (explicit, never
   silent); the firmware version is still verified. Use this when the device
   exposes no serial at all.

In both cases the claim for an unprovisioned device is inherently weaker than
for a provisioned one (neither the `Not provisioned` serial nor the shared
firmware version is device-unique). The BLE MAC identifies the endpoint; the
strong per-device secret only exists once a device is provisioned with a real
serial.

> Firmware channel note: `v1.7.52` corresponds to the Beta channel per the
> project's ecosystem report. The firmware field can vary by channel/device — no
> action needed, just be aware when entering it.
