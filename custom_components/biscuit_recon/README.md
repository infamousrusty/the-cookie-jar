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

- **Discovery:** a Biscuit in range of any adapter/proxy appears under
  Settings → Devices & Services → Discovered. Add it; it becomes a device with
  Link / Scan state / Last BT / Last Wi-Fi AP sensors.
- **Commands:** call the `biscuit_recon.run_command` service with the target
  device and a catalogue `key` (e.g. `scan_all`, `sniffbt_all`). `stop_scan`
  stops a scan.
- **Options:** per device — `attacks_enabled` (default off), MAC handling
  (data minimisation), RSSI floor.

## Attacks (gated)

Attack commands are refused unless the device's `attacks_enabled` option is on
**and** the service call carries `confirm` equal to the command key (e.g.
`atk_rickroll`). Every attack/sensitive command — allowed or refused — is written
to `biscuit-audit.log` in the HA config directory and to the HA log. See
`../../docs/command-catalogue.md` and `../../docs/legal-compliance.md`. Offensive
commands are for equipment you own or are explicitly authorised to test.

## Status

The pure-logic core is unit-tested. The HA/Bluetooth glue (discovery, proxy
connection, entities, services) follows current HA patterns but needs validation
on a live HA instance with a Biscuit and a Bluetooth proxy — flagged as an open
item in the PR.
