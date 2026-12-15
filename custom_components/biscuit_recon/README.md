# Biscuit Recon — Home Assistant custom integration

Connect to Biscuit devices over Home Assistant's **own Bluetooth stack**, so a
Biscuit is reachable through **any ESPHome Bluetooth Proxy node** (with active
connections enabled) **or** a local adapter. The Home Assistant host does **not**
need its own Bluetooth adapter — proxy-only deployments are first-class.

This is the proxy-capable counterpart to the `bridge/` add-on (which needs a
local adapter). Both reuse the same tested core logic (parser, command
catalogue, attack gating, data minimisation); the copy under `core/` is kept
byte-identical to `bridge/biscuit_bridge/` by `scripts/sync_core.sh` and a drift
test.

## Why an integration (not the add-on) for proxies

ESPHome Bluetooth Proxy **active connections** are brokered inside Home Assistant
core. An add-on runs in a separate container and cannot use them, so proxy-only
GATT connect/command must run as an integration. This integration uses
`bluetooth.async_ble_device_from_address(..., connectable=True)` +
`bleak_retry_connector.establish_connection`, which route over the best path
(adapter or proxy) automatically.

## Install

Copy `custom_components/biscuit_recon/` into your HA config's
`custom_components/` directory (or install via HACS as a custom repo) and
restart Home Assistant. Requires the Bluetooth integration and at least one
Bluetooth source — a local adapter **or** an ESPHome Bluetooth Proxy with
`bluetooth_proxy:` active connections.

## Use

- **Discovery:** a Biscuit in range of an adapter or an **active** proxy appears
  under Settings → Devices & Services → Discovered. Add it; it becomes a device with
  Link / Scan state / Last BT / Last Wi-Fi AP sensors, a **Last seen** and
  **Connection path** diagnostic, and a **Connectivity** binary sensor.
- **Commands:** call the `biscuit_recon.run_command` action with the target
  device and a catalogue `key` (e.g. `scan_all`, `sniffbt_all`). `stop_scan`
  stops a scan. See [After adding a Biscuit](#after-adding-a-biscuit).
- **Options:** per device — `attacks_enabled` (default off), **region** (terms
  of use), MAC handling (data minimisation), RSSI floor.

In the default **hashed** MAC mode an observed Bluetooth address is shown as a
keyed hash. The key is a random 32-byte secret created for each Biscuit when it
is first set up and kept in the config entry; it is never shown, logged or put
in diagnostics. Removing a Biscuit and adding it again creates a new key, so
pseudonyms from before no longer match (that is how to rotate it).

## After adding a Biscuit

A claimed Biscuit is connected and **idle**. Its device page shows the sensors
above and nothing else: the integration has no panel and no buttons
([ADR-0011](../../docs/architecture/decisions/0011-integration-as-proxy-transport.md)),
and a Biscuit reports nothing until it is told to scan. So right after set-up
*Scan state* is `idle`, *Last BT observation* and *Last Wi-Fi AP* are
`unknown`, and the diagnostics download has empty `counts`. That is the
expected state, not a fault.

To see data, start a scan from **Developer tools → Actions** (or from an
automation or a dashboard button that calls the same action):

```yaml
action: biscuit_recon.run_command
data:
  device_id: <pick the Biscuit in the UI>
  key: sniffbt_all   # Bluetooth; scan_all for Wi-Fi APs and stations
```

*Scan state* changes to the key, the counts appear as attributes of *Scan
state*, and the two observation sensors follow the stream. Stop it with:

```yaml
action: biscuit_recon.stop_scan
data:
  device_id: <the same device>
```

Enabling attacks in the options changes none of this: it only arms the
interlocks for the attack keys, which still need a `confirm` on every call.

## Device health & diagnostics

Per-node health is surfaced through Home Assistant's own mechanisms, which
matters for proxy-only deployments that need to see when a Biscuit drops:

- a **Connectivity** binary sensor (`device_class: connectivity`) — on when
  connected and recently seen, off when the node drops;
- **Last seen** (timestamp) and **Connection path** (proxy vs local adapter, and
  which scanner) diagnostic sensors; observation sensors go `unavailable` on a
  drop;
- a redacted **diagnostics** download from the device page. Device identifiers
  and the names observed devices and networks give themselves are personal
  data and are redacted, in every MAC mode, and any hardware address left
  inside another value (the proxy's own, in the scanner name) is removed.

A dropped link is noticed when it happens and shown at once; the next command
reconnects. The integration does not yet reconnect by itself.

Everything a Biscuit sends is treated as untrusted. A line longer than 2,048
bytes is dropped whole, entity state is written at most once a second while a
scan streams results (the first result immediately), and a repeated
`TIME:REQUEST:` is answered at most once every 10 seconds. The health
attributes count `dropped_lines` and `line_errors`.

## When a Biscuit will not connect

Home Assistant marks each advertisement with whether the scanner that received
it can open connections. A proxy without active connections forwards the
advertisement and nothing more, so the Biscuit is visible in Home Assistant
(`connectable: false` in the Bluetooth advertisement monitor), is not
auto-discovered, and cannot be claimed. The claim step and the log tell the
three cases apart:

- **not seen**: no adapter or proxy hears that address. Check the address, power
  and range, and that the phone app is disconnected.
- **not connectable**: only a passive scanner hears it; the log names the
  scanner. Enable `bluetooth_proxy: active: true` on an ESPHome proxy in range
  (`esphome/bluetooth-proxy-node.yaml` does), or add a Bluetooth adapter.
  `esphome/biscuit-recon-node.yaml` is passive by design.
- **cannot connect**: a connectable scanner hears it and the connection failed.
  Disconnect the phone app (a Biscuit accepts one central at a time) and check
  the proxy has a free connection slot; the log has the reason.

After set-up the same classification is the `reachability` attribute of the
**Connectivity** binary sensor (`connectable`, `passive_only`, `not_seen`), as
of the last connection attempt.

## Attacks (three-interlock gated)

Offensive commands are gated by **three interlocks**, all required:

1. **First-run terms acceptance** — a one-time, per-device legal acknowledgement
   recorded in a permanent, tamper-evident ledger. Enabling *attacks* in the
   device options routes you through the terms step for your region.
2. **Master switch** (`attacks_enabled`, default off) — cannot be armed without
   (1).
3. **Per-command confirmation** — the service call must carry `confirm` equal to
   the command key (e.g. `atk_rickroll`), every time.

Every attack/sensitive command — allowed or refused — and every acceptance is
written to `biscuit-audit.log` in the HA config directory and to the HA log; the
acceptance ledger is `biscuit-acceptance.jsonl`. See
[`../../docs/legal-interlock.md`](../../docs/legal-interlock.md),
`../../docs/command-catalogue.md`, and `../../docs/legal-compliance.md`.
Offensive commands are for equipment you own or are explicitly authorised to
test.

## Status

The pure-logic core is unit-tested. The HA/Bluetooth glue (discovery, proxy
connection, entities, services) follows current HA patterns but needs validation
on a live HA instance with a Biscuit and a Bluetooth proxy — flagged as an open
item in the PR.
