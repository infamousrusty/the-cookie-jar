# Device onboarding — claim by serial

How a Biscuit is added to the Home Assistant integration. The model is
**claim-based** (the owner's chosen best-practice / defence-in-depth path): a
user cannot add just any in-range Biscuit — they must know and enter the
device's serial, which is verified against the device before setup completes.

## Why claim-by-serial

Biscuits advertise over BLE and are therefore discoverable by any HA Bluetooth
proxy or adapter in range. Discovery alone (click-to-add) would let a user add a
neighbour's Biscuit. To prevent that, onboarding requires the serial as a claim
secret.

Two identifiers are involved:

- **BLE MAC** — always visible by nature of the radio. Used as the stable
  per-endpoint identifier (HA `unique_id`) and surfaced for identification.
- **Serial number** — exposed over GATT once connected. Used as the claim
  secret. It isn't known before connecting for some devices (e.g. DIY
  Biscuits), so it can't gate *discovery*; it gates *completion of setup*.

## The flow

```mermaid
flowchart TD
    F["Flash the node<br/>(respective flashing tool)"] --> A["Add in the Biscuit app<br/>→ read SERIAL (+ MAC)"]
    A --> D["Disconnect the app<br/>(one BLE central at a time)"]
    D --> DISC["HA discovers the Biscuit<br/>via proxy/adapter"]
    DISC --> ENTER["Config flow: user enters SERIAL"]
    ENTER --> CONN["HA connects + reads the<br/>serial over GATT"]
    CONN --> MATCH{"entered == device serial?"}
    MATCH -- "yes" --> OK["Create device<br/>(unique_id = BLE MAC)"]
    MATCH -- "no" --> ERR["Refuse: serial_mismatch"]
    CONN -- "no serial readable" --> FC["Refuse: serial_unavailable<br/>(fail closed)"]
    CONN -- "cannot connect" --> CC["Refuse: cannot_connect<br/>(retry)"]
```

Prerequisites (documented in the [quick start](quickstart.md)): flash the node;
add it in the Biscuit app to read the serial; disconnect the app.

## Verification is fail-closed

Setup completes **only** when the integration reads a serial from the device and
it matches what the user entered. If it cannot connect, or the device exposes no
readable serial, setup is **refused** — it never falls back to adding an
unverified device. Matching is case- and whitespace-insensitive
(`core/onboarding.py: serials_match`).

## Where the serial is read — NEEDS HARDWARE CONFIRMATION

> **Open item / buildability note.** The public Biscuit BLE protocol
> ([biscuit-ble-protocol.md](biscuit-ble-protocol.md)) and the reference client
> document a **Status** characteristic (`…26aa`, read, "JSON health") and a
> **Settings** characteristic (`…26ab`, read, "JSON config"), but **do not fix
> the field that carries the serial**. The implementation therefore, in order:
>
> 1. reads the **Status** characteristic, parses JSON, and looks for the serial
>    under candidate keys (`serial`, `serial_number`, `sn`, …, case-insensitive,
>    one level of nesting) — `core/onboarding.py: SERIAL_KEY_CANDIDATES`;
> 2. falls back to the **Settings** characteristic the same way;
> 3. falls back to the standard **Device Information Service** Serial Number
>    String (`0x2A25`).
>
> This must be **confirmed against real hardware** and then pinned to the exact
> characteristic + field. Until confirmed, a wrong source means a valid serial
> won't verify (onboarding is blocked, not bypassed — safe but inconvenient). If
> your DIY Biscuits carry the serial elsewhere, or self-assign it, tell the
> maintainer so the source can be fixed. This is the single step that is not
> fully grounded in the confirmed protocol; everything else follows HA's config-
> flow and Bluetooth model.

## DIY Biscuits without a factory serial

If a device genuinely exposes no serial, verification fails closed and it can't
be claimed through this path. Options to decide once hardware behaviour is
confirmed: have DIY firmware expose a serial in the Status/Settings JSON (or
DIS), or add an explicit, documented fallback (e.g. claim by MAC) — not enabled
by default because it weakens the claim control.
