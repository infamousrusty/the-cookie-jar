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
  **Connection path** diagnostic, a **Connectivity** binary sensor, and
  buttons to start a Bluetooth or Wi-Fi scan and to stop one.
- **Commands:** call the `biscuit_recon.run_command` action with the target
  device and a catalogue `key` (e.g. `scan_all`, `sniffbt`), with optional
  `args` such as `type=airtag` or `channels=1,6,11`. For Bluetooth scans the
  `biscuit_recon.start_bt_scan` action offers the scan type as a dropdown: `all`,
  `airtag`, `flipper`, `flock`, `axon`, `meshtastic`, `findmy`, `samsung`, `meta`,
  `nyanbox`, `biscuit` or `ibeacon`. The last six were read from firmware v1.7.52;
  firmware that does not know a type runs the general scan instead.
  `stop_scan` stops a scan. See [After adding a Biscuit](#after-adding-a-biscuit).
- **Options:** per device — `attacks_enabled` (default off), **region** (terms
  of use), MAC handling (data minimisation), RSSI floor.
- **In The Cookie Jar app:** every Biscuit set up here also shows under
  **Control, Devices** in the app's interface, with its link, scan state and
  counts, and can be driven as fully as through this integration — the whole
  command catalogue, offensive commands included. The app uses the WebSocket
  commands this integration registers: `biscuit_recon/devices` and
  `biscuit_recon/command`, those under `biscuit_recon/observations` for what a
  Biscuit has heard lately, and those under `biscuit_recon/capture` for the capture
  tool. All need a Home Assistant administrator, and `biscuit_recon/command`
  routes each command through this integration's own `async_run_command`, so the three attack interlocks (terms accepted, master
  switch, per-command confirm) and the audit log apply exactly as they do to
  the `run_command` action. The app is a second admin surface, not a weaker
  path
  ([ADR-0016](../../docs/architecture/decisions/0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)).

In the default **hashed** MAC mode an observed Bluetooth address is shown as a
keyed hash. The key is a random 32-byte secret created for each Biscuit when it
is first set up and kept in the config entry; it is never shown, logged or put
in diagnostics. Removing a Biscuit and adding it again creates a new key, so
pseudonyms from before no longer match (that is how to rotate it).

The **RSSI floor** leaves out what is heard more weakly: Bluetooth devices, Wi-Fi
clients, probe requests, disconnect frames and detections, but not access points.
It is new for Wi-Fi clients, so their count can be lower than before with the same
floor.

## After adding a Biscuit

A claimed Biscuit is connected and **idle**, and it reports nothing until it
is told to scan. So right after set-up *Scan state* is `idle`, *Last BT
observation* and *Last Wi-Fi AP* are `unknown`, and the diagnostics download
has empty `counts`. That is the expected state, not a fault.

The device page has three buttons:

| Button | Sends | Effect |
| --- | --- | --- |
| **Start Bluetooth scan** | `sniffbt_all` | *Scan state* becomes `sniffbt_all`; *Last BT observation* follows the stream |
| **Start Wi-Fi scan** | `scan_all` | *Scan state* becomes `scan_all`; *Last Wi-Fi AP* follows the stream |
| **Stop scan** | stop | *Scan state* returns to `idle` |

The counts are attributes of *Scan state*. A press on a Biscuit whose link has
dropped reconnects first; one that cannot be reached fails and says why.

The buttons offer passive scans only and cannot run an attack
([ADR-0015](../../docs/architecture/decisions/0015-passive-scan-buttons-on-the-biscuit-recon-device.md)).
Every other catalogue command is an action call, from **Developer tools →
Actions**, an automation or your own dashboard button:

```yaml
action: biscuit_recon.run_command
data:
  device_id: <pick the Biscuit in the UI>
  key: scan_ap   # any key from docs/command-catalogue.md
```

`biscuit_recon.stop_scan` with the same `device_id` stops it. Enabling attacks
in the options changes none of this: it only arms the interlocks for the
attack keys, which still need a `confirm` on every call.

`sniff_pmkid_d` and `sniff_pmkid_dl` are attack keys too, since they send
deauthentication frames. They used to run as ordinary scans, so an automation
that uses one needs attacks enabled, the terms accepted and
`confirm: sniff_pmkid_d` (or `sniff_pmkid_dl`) added to its data.

What a scan finds beyond access points, clients and Bluetooth devices (probe
requests, disconnect frames, Flock cameras and the like) is listed in the app's
**Live results** and creates no entity.

## Device health & diagnostics

Per-node health is surfaced through Home Assistant's own mechanisms, which
matters for proxy-only deployments that need to see when a Biscuit drops:

- a **Connectivity** binary sensor (`device_class: connectivity`) — on when
  connected and recently seen, off when the node drops, or when it leaves a command
  unanswered for ten seconds and has not been heard for two minutes;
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
attributes count `dropped_lines` and `line_errors`, and `last_error` is a code:
`biscuit_refused` or `biscuit_error`. What the Biscuit said about it can name a
network or a device, so only the app's interface shows it.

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
