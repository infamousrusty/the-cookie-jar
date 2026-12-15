# MQTT topic & entity schema

Authoritative topic layout for the fleet. All topics are rooted at
`biscuit/<node_id>/…`. `<node_id>` is slugified (alphanumeric, `-`, `_`).

## Topic tree

| Topic | Dir | QoS | Retain | Payload |
|---|---|---|---|---|
| `biscuit/<node_id>/status` | node→HA | 1 | yes | `online` / `offline` (LWT sets `offline`) |
| `biscuit/<node_id>/telemetry` | node→HA | 0 | yes | JSON: link + MCU health (`c5Connected`, `wroomHeap`, `c5Heap`, `temperatureC`, …) |
| `biscuit/<node_id>/observation/bt` | node→HA | 0 | no | JSON: one BLE/Classic observation |
| `biscuit/<node_id>/observation/ap` | node→HA | 0 | no | JSON: one Wi-Fi AP observation |
| `biscuit/<node_id>/observation/sta` | node→HA | 0 | no | JSON: one Wi-Fi station observation |
| `biscuit/<node_id>/devices` | node→HA | 1 | yes | JSON: Biscuit devices discovered in range |
| `biscuit/<node_id>/connected` | node→HA | 1 | yes | BLE address of the connected Biscuit (or empty) |
| `biscuit/<node_id>/scan` | node→HA | 1 | yes | scan state: `idle` / `wifi` / `bt` |
| `biscuit/<node_id>/connection` | node→HA | 1 | yes | how this node's broker connection is protected: `tls-mutual` (verified TLS with a client certificate), `tls` (verified TLS) or `local` (plain MQTT that stays inside the Home Assistant host, or on the bridge's own machine) |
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

### Wi-Fi AP observation payload

```json
{
  "ssid": "ExampleNet",
  "bssid": "AA:BB:CC:00:11:22",
  "channel": 149,
  "band": "5GHz",                 // derived: 5GHz (ch 32–177) else 2.4GHz
  "rssi": -43,
  "security": "[WPA2_WPA3_PSK]",
  "ts": "2026-12-13T07:00:00.000+00:00"
}
```

### Wi-Fi station observation payload

```json
{ "mac": "11:22:33:44:55:66", "rssi": -60, "fields": ["…"], "ts": "…" }
```

Station field semantics are not fixed in the public protocol, so the raw
`fields` are preserved and `mac`/`rssi` are best-effort.

### Devices / connection / scan state

- `devices`: `{"devices":[{"address":"AA:BB:…","name":"Biscuit","rssi":-50}]}`
- `connected`: the BLE address of the Biscuit currently connected, or empty.
- `scan`: `idle` | `wifi` | `bt`.

### Telemetry payload

Passed through from the node's `{"v":1,...}` frame, e.g.:

```json
{"v":1,"c5Connected":true,"wroomHeap":41200,"c5Heap":98300,"temperatureC":41,"wroomCpuMhz":160,"c5CpuMhz":240,"c5State":"ready"}
```

## Connection behaviour

The bridge does not need the broker to be there when it starts. It connects in
the background and keeps trying, with a delay that doubles from 1 second to a
ceiling of 60 seconds, both at start and after a connection is lost. BLE
control and the web UI run meanwhile; the Overview page shows whether the
broker is connected.

- **A broker setting that cannot be used is not retried.** No connection
  profile chosen, a CA certificate that is missing or is not a certificate,
  half a client-certificate pair or a key with a passphrase cannot come right
  by waiting. The bridge logs a set-up finding (`set-up needed [MQTT-03] …`,
  with what was checked and the one action that resolves it), shows it on the
  Overview page, opens no connection and sends no credential until it is
  restarted with the setting corrected. BLE control and the web UI run as
  usual. The codes are listed in `addon/README.md`.
- **The `homeassistant` profile asks the Supervisor before every attempt.**
  The Mosquitto app withdraws its registration while it is stopped and writes
  it again, possibly with a new password, when it starts. So the bridge reads
  the registration at each attempt, on the same 1 to 60 second schedule, and
  checks it each time: the provider, and that every address the broker's name
  resolves to is inside the host's internal network. While no broker is
  registered it shows `MQTT-01` and connects by itself when one appears; no
  restart is needed. An address outside the host fails the attempt before any
  socket is opened.
- **The tier is published on every connect.** `connection` is restated with
  the other retained state, and the log names the broker, the transport and
  the account at each start when the connection is not encrypted.
- **Nothing is queued while disconnected.** Observations are only useful live,
  and a queue would grow for as long as the outage lasted. Messages published
  with no connection are dropped.
- **Retained state is restated on every connect:** `status` (`online`), the
  discovery configurations, `devices`, `connected` and `scan`, with their
  current values. A broker that lost its retained messages, or a state that
  changed during the outage, is corrected as soon as the bridge is back.
- **Refused is not connected.** If the broker rejects the credentials the node
  never shows `online`; the bridge logs the broker's reason and retries,
  because the account may be corrected on the broker.
- **TLS verification is never relaxed by retrying.** A certificate that does
  not verify fails in the handshake every time, before any credential is sent.
- Failures are logged with their cause (refused, name not resolved, timed
  out, certificate not verified): as a warning on the 1st, 2nd, 4th, 8th …
  attempt and whenever the cause changes, at debug level otherwise.
- **A session the broker ends without answering is a failure too.** A broker
  that requires a client certificate gives its verdict after the TLS
  handshake, so no attempt fails and nothing is refused: the connection just
  closes. That is logged as "the connection ended before the broker accepted
  the session", with the TLS library's reason, and counted like any other
  failed attempt.
- On a clean stop the bridge publishes `offline` itself; if it dies, the
  broker publishes the Last Will.

## Commands (HA → node)

Published to `biscuit/<node_id>/cmd`:

| `command` | Args | Bucket | Biscuit CMD | Status |
|---|---|---|---|---|
| `discover` | — | conn | — (BLE scan) | ✅ |
| `connect` | `address` | conn | — | ✅ |
| `disconnect` | — | conn | — | ✅ |
| `start_wifi_scan` | `mode` = `ap`\|`all` | device | `CMD:scanap:` / `CMD:scanall:` | ✅ confirmed |
| `start_bt_scan` | `type` = `all` | device | `CMD:sniffbt:type=all` | ✅ confirmed |
| `stop_scan` | — | device | `CMD:stopscan:` | ✅ confirmed |
| `set_min_rssi` | `value` (−120…0) | local | — | ✅ |
| `ping` / `get_status` | — | local | — | ✅ |
| `reannounce` | — | local | — | ✅ |

Device (scan) commands require a connected Biscuit; if none is connected they
return `{"ok":false,"error":"not_connected"}`.

**Full catalogue.** Any documented command can be run by catalogue key:
`{"command":"run","key":"scan_all"}` (see `command-catalogue.md`). Attack
commands are **gated**: they require the deployment master switch
(`attacks_enabled`) **and** an explicit per-invocation confirmation
(`"confirm":"<key>"`), e.g.
`{"command":"run","key":"atk_rickroll","confirm":"atk_rickroll"}`. Every
attack/sensitive command is written to an append-only audit log (allowed or
refused). Unknown keys/commands are rejected — the bridge emits only documented
commands and never automates attacks.

**Attack commands and the shared broker account.** When the app uses the
Supervisor's shared service account (the `homeassistant` profile without a
login of its own), an attack command that arrives on `cmd` is refused with
`{"ok":false,"error":"attack_not_accepted_over_mqtt"}` and audited, whatever
it carries: on a stock broker anything that can log in can publish there, so
the confirmation says nothing about who sent it. The same command from the
app's own interface is handled as before. Scanning commands are not affected.
With the `tls` profile, or with the node's own login, nothing changes.

Example:

```json
{"command":"start_wifi_scan","mode":"all"}
```

Result on `biscuit/<node_id>/cmd/result`:

```json
{"ok":true,"command":"start_wifi_scan","sent":"CMD:scanall:"}
```

## Home Assistant discovery

Each node publishes retained discovery configs under the HA discovery prefix
(default `homeassistant`):

- `homeassistant/sensor/biscuit_<node_id>/bt/config` — "Last BT observation".
- `homeassistant/sensor/biscuit_<node_id>/ap/config` — "Last Wi-Fi AP".
- `homeassistant/sensor/biscuit_<node_id>/connected/config` — "Connected Biscuit".
- `homeassistant/sensor/biscuit_<node_id>/scan/config` — "Scan state".
- `homeassistant/sensor/biscuit_<node_id>/broker_connection/config` — "Broker
  connection" (diagnostic): `tls-mutual`, `tls` or `local`, from the
  `connection` topic.
- `homeassistant/binary_sensor/biscuit_<node_id>/link/config` — "Node link"
  (connectivity, driven by the LWT `status` topic).

Route 1 (ESPHome) nodes create their own entities via the native API; the MQTT
discovery entries above are produced by the Route 2 (BLE↔MQTT) bridge.
