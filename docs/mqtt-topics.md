# MQTT topic & entity schema

Authoritative topic layout for the fleet. All topics are rooted at
`biscuit/<node_id>/…`. `<node_id>` is slugified (alphanumeric, `-`, `_`).

## Topic tree

| Topic | Dir | QoS | Retain | Payload |
|---|---|---|---|---|
| `biscuit/<node_id>/status` | node→HA | 1 | yes | `online` / `offline` (LWT sets `offline`) |
| `biscuit/<node_id>/telemetry` | node→HA | 0 | yes | JSON: link + MCU health (`c5Connected`, `wroomHeap`, `c5Heap`, `temperatureC`, …) |
| `biscuit/<node_id>/observation/bt` | node→HA | 0 | no | JSON: one BLE/Classic observation |
| `biscuit/<node_id>/observation/wifi` | node→HA | 0 | no | JSON: one Wi-Fi observation (reserved; not emitted yet) |
| `biscuit/<node_id>/cmd` | HA→node | 1 | no | JSON command (see below) |
| `biscuit/<node_id>/cmd/result` | node→HA | 1 | no | JSON command acknowledgement |

### BT observation payload

```json
{
  "id":   "a1b2c3d4e5f6…",      // pseudonymised device id (see privacy mode)
  "name": "JBL Flip",            // device name as advertised (untrusted text)
  "rssi": -67,                    // dBm
  "type": "BLE",                  // BLE | CLASSIC | MESHTASTIC | AXON | IBEACON | …
  "ts":   "2026-12-13T07:00:00.000+00:00"
}
```

`id` is **not** the raw MAC unless privacy mode is `raw`. In `hashed` mode it is
a keyed BLAKE2b digest (stable within a deployment, broken by rotating the key);
in `truncated` mode it is the OUI only. See `legal-compliance.md`.

### Telemetry payload

Passed through from the node's `{"v":1,...}` frame, e.g.:

```json
{"v":1,"c5Connected":true,"wroomHeap":41200,"c5Heap":98300,"temperatureC":41,"wroomCpuMhz":160,"c5CpuMhz":240,"c5State":"ready"}
```

## Commands (HA → node)

Published to `biscuit/<node_id>/cmd`:

| `command` | Args | Serviced by | Status |
|---|---|---|---|
| `ping` | — | bridge (local) | ✅ works today |
| `get_status` | — | bridge (local) | ✅ works today |
| `set_min_rssi` | `value` (dBm, −120…0) | bridge (local) | ✅ works today |
| `reannounce` | — | bridge (local) | ✅ works today |
| `scan_start` / `scan_stop` | — | UART write | ⛔ gated — framing unverified |
| `set_channel` | `channel` | UART write | ⛔ gated — framing unverified |
| `set_role` | `role` | UART write | ⛔ gated — framing unverified |

Example:

```json
{"command":"set_min_rssi","value":-90}
```

Result on `biscuit/<node_id>/cmd/result`:

```json
{"ok":true,"command":"set_min_rssi","value":-90}
```

UART-write commands return `{"ok":false,"error":"uart_write_disabled"}` until an
operator enables `allow_uart_write` **after** confirming the framing on
hardware. The bridge never injects guessed frames onto the inter-MCU bus.

## Home Assistant discovery

Each node publishes retained discovery configs under the HA discovery prefix
(default `homeassistant`):

- `homeassistant/sensor/biscuit_<node_id>/bt/config` — "Last BT observation"
  (state = `id`, attributes = full observation JSON).
- `homeassistant/binary_sensor/biscuit_<node_id>/link/config` — "Node link"
  (connectivity, driven by the LWT `status` topic).

Route 1 (ESPHome) nodes create their own entities via the native API; the MQTT
discovery entries above are produced by the Route 2 bridge.
