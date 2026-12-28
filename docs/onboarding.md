# Adding a Biscuit: claim by serial

How a Biscuit is added to The Cookie Jar in Home Assistant, from the app's **Add
your Biscuit** button or from **Settings → Devices & services**. The model is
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
    D --> DISC["Choose it from the list of Biscuits<br/>Home Assistant hears, or type its address"]
    DISC --> OLD{"still in Biscuit Recon?"}
    OLD -- "yes" --> TAKE["Confirm: take it over with<br/>its options and entities"]
    OLD -- "no" --> ENTER["Enter FIRMWARE,<br/>and SERIAL or tick 'claim by MAC'"]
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

## Other boards and no Biscuit

The first form also has the choice **No Biscuit, only other boards**, as long as no Biscuit
has been added. It adds an entry that only loads the integration, so that the app can reach
[boards with another firmware](devices/transit.md#the-relay-in-home-assistant) through Home
Assistant. Nothing is claimed with it. The app makes this choice by itself when it is
needed.

## Taking over a Biscuit from Biscuit Recon

Biscuit Recon was the integration's name before 1.0.0-alpha.10. A Biscuit that is
set up there has been claimed already, on this Home Assistant and by its
administrator, so it is taken over instead of claimed again: nothing is typed, and
nothing is read from the device. The dialog names the Biscuit and asks for a
confirmation. If the Biscuit is in The Cookie Jar already, the dialog offers only to
remove it from Biscuit Recon. The [quick start](quickstart.md#coming-from-biscuit-recon) says what
stays and what changes. A dialog that is closed changes nothing.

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
> 1. reads the standard **Device Information Service**: Serial Number String
>    (`0x2A25`), Firmware Revision (`0x2A26`), then Software Revision
>    (`0x2A28`) if there is no firmware revision;
> 2. for a factor that service did not give, reads **Status** and then
>    **Settings**, parses the JSON, and looks for the serial and firmware under
>    candidate keys (`serial`/`sn`/…; `firmware`/`fw`/`version`/…,
>    case-insensitive, one level of nesting) —
>    `core/onboarding.py: SERIAL_KEY_CANDIDATES` / `FIRMWARE_KEY_CANDIDATES`.
>
> The standard service comes first on the evidence of the vendor images
> (static analysis only, nothing executed): the WROOM `v1.7.0` and the
> single-MCU C5 `v1.7.52` images both register service `0x180A` with `0x2A29`
> ("Biscuit Shop"), `0x2A24`, `0x2A26` (the image's own version string) and
> `0x2A25`, and the Status JSON they build has no firmware or serial key
> (`status`, `battery`, `sd`, `op`, partition and OTA fields). A key guessed
> out of the JSON, such as a configuration `version`, must not win over the
> standard slot.
>
> **Confirmed on hardware, in part (2026-12-15).** A DIY XIAO ESP32-C5 on
> firmware `v1.7.52` was claimed by MAC through an ESPHome Bluetooth proxy on
> release `1.0.0-alpha.2`: the firmware factor was read from the device and
> verified, and the connection held. That release still read the JSON first,
> so the claim shows that a firmware version is readable and equal to the
> app's, not which of the two sources supplied it. A claim on a release with
> the order above, and a claim of a device with a provisioned serial, are
> still to be confirmed. A wrong source means a valid value won't verify
> (onboarding is blocked, not bypassed — safe but inconvenient).

## DIY Biscuits without a factory serial

Confirmed on hardware: a DIY XIAO ESP32-C5 ("Xiao Biscuit" / "Cookie C5") shows
**Serial Number: `Not provisioned`** and **Firmware: `v1.7.52`** in the Biscuit
app. Serials are **not** self-assigned. Two supported ways to claim such a
device:

1. **Enter `Not provisioned` as the serial** — if the device actually broadcasts
   that literal string, it is verified like any other serial. Note this is the
   same for every unprovisioned device, so it is not a device-unique secret; the
   firmware factor and the MAC (the real endpoint identity) carry the weight.
   The literal does not occur in the `v1.7.0` or `v1.7.52` images, so it is
   probably the app's own text for an empty serial; expect to need option 2.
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
