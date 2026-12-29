# MQTT topic & entity schema

Authoritative topic layout for the fleet. All topics are rooted at
`biscuit/<node_id>/…`. `<node_id>` is slugified (alphanumeric, `-`, `_`).

## Topic tree

| Topic | Dir | QoS | Retain | Payload |
|---|---|---|---|---|
| `biscuit/<node_id>/status` | node→HA | 1 | yes | `online` / `offline` (LWT sets `offline`) |
| `biscuit/<node_id>/telemetry` | node→HA | 0 | yes | JSON: link + MCU health (`c5Connected`, `wroomHeap`, `c5Heap`, `temperatureC` and four more, see below) |
| `biscuit/<node_id>/observation/bt` | node→HA | 0 | no | JSON: one BLE/Classic observation |
| `biscuit/<node_id>/observation/ap` | node→HA | 0 | no | JSON: one Wi-Fi AP observation |
| `biscuit/<node_id>/observation/sta` | node→HA | 0 | no | JSON: one Wi-Fi station observation |
| `biscuit/<node_id>/devices` | node→HA | 1 | yes | JSON: Biscuit devices discovered in range |
| `biscuit/<node_id>/connected` | node→HA | 1 | yes | BLE address of the connected Biscuit (or empty) |
| `biscuit/<node_id>/link` | node→HA | 1 | yes | the link to the Biscuit: `disconnected` / `connected` / `reconnecting` / `pending` |
| `biscuit/<node_id>/scan` | node→HA | 1 | yes | scan state: `idle` / `wifi` / `bt`, or a catalogue key (see below) |
| `biscuit/<node_id>/connection` | node→HA | 1 | yes | how this node's broker connection is protected: `tls-mutual` (verified TLS with a client certificate), `tls` (verified TLS), `local` (plain MQTT that stays inside the Home Assistant host, or on the bridge's own machine) or `plain` (plain MQTT across the local network, by the operator's opt-in) |
| `biscuit/<node_id>/cmd` | HA→node | 1 | no | JSON command (see below) |
| `biscuit/<node_id>/cmd/result` | node→HA | 1 | no | JSON command acknowledgement |
| `biscuit/<node_id>/receiver/status` | node→HA | 1 | yes | `online` / `offline`: whether the upload receiver answers the bridge's polls with its counters; a single answer that is late does not count (only with the receiver switched on) |
| `biscuit/<node_id>/receiver/state` | node→HA | 1 | yes | JSON: the upload receiver's counters (see below) |
| `biscuit/<node_id>/receiver/first_seen` | node→HA | 1 | no | JSON: one first-seen device event (opt-in, off by default; see below) |
| `biscuit/<node_id>/receiver/senders/<id>/state` | node→HA | 1 | yes | JSON: how one sender of the receiver is, and how much it heard (opt-in, off by default; see below) |
| `biscuit/<node_id>/receiver/finding` | node→HA | 1 | no | JSON: one new finding (the same option) |

### BT observation payload

```json
{
  "id":   "a1b2c3d4e5f6…",      // pseudonymised device id (see privacy mode)
  "name": "JBL Flip",            // device name as advertised (untrusted text)
  "rssi": -67,                    // dBm
  "type": "BLE",                  // BLE | CLASSIC | MESHTASTIC | AXON | IBEACON | AIRTAG | …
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
  "band": "5GHz",                 // derived: 5GHz (ch 32–196) else 2.4GHz
  "rssi": -43,
  "security": "[WPA2_WPA3_PSK]",
  "ts": "2026-12-13T07:00:00.000+00:00"
}
```

### Wi-Fi station observation payload

```json
{
  "id": "a1b2c3d4e5f6…",         // pseudonymised, as for Bluetooth
  "bssid": "AA:BB:CC:00:11:22",   // access point it was heard with, or null
  "channel": 6,                   // or null
  "band": "2.4GHz",               // or "" without a channel
  "rssi": -60,                    // or null; slightly above 0 right beside the device
  "ts": "2026-12-13T07:00:00.000+00:00"
}
```

A station is usually somebody's phone or laptop, so its address is published
only as the privacy mode shows it, and not at all when `drop_randomised` applies
to it. Up to 1.0.0-alpha.8 this payload held the raw address (`mac`) and the raw
record (`fields`) in every mode.

### What holds for all three

- Nothing weaker than `min_rssi` is published. Up to 1.0.0-alpha.9 this did not hold
  for access points.
- Names are at most 64 printable characters. Unless the privacy mode is `raw`, an
  address in the name of a Bluetooth device is replaced by `(address)`.
- What may leave, and how each kind of device is named, is one table:
  [what leaves of what a scan hears](security.md#what-leaves-of-what-a-scan-hears).

### Not published

Probe requests, disconnect frames, detections (Flock cameras, Pineapples,
Pwnagotchis, Meta glasses, nyanBOX badges, other Biscuits) and frame counts are
shown in the app's Live results only, and so is every single beacon of
`sniff_beacon`
([ADR-0035](architecture/decisions/0035-listen-for-several-things-in-turns.md)).

### Devices / connection / scan state

- `devices`: `{"devices":[{"address":"AA:BB:…","name":"Biscuit","rssi":-50}]}`
- `connected`: the BLE address of the Biscuit currently connected, or empty.
- `link`: what the bridge's own Bluetooth link is doing.
  - `connected`: it stands, to the Biscuit in `connected`.
  - `reconnecting`: it was lost, and the bridge is trying to restore it, first
    after a second, then less and less often, and at least once a minute.
    `connected` is empty meanwhile. How soon a loss is noticed is up to
    Bluetooth: at once when the Biscuit ends the link, and after the link's
    supervision timeout (some seconds) when it is switched off or out of range.
  - `pending`: a `release` left the Biscuit to another program, and it is not back yet.
    It is connected again after 10 minutes, or as soon as it has been gone and is found
    again. It stays `pending` for as long as that takes.
  - `disconnected`: no link is wanted.
- `scan`: `idle`; `wifi` or `bt` after `start_wifi_scan` or `start_bt_scan`; or the
  catalogue key of a scan started with `run` or from the app's interface, such as
  `scan_all` or `wardriveall`. While scans take turns it changes with
  them, except from one `type` of `sniffbt` to another, which it does not tell
  apart. It is `idle` also when the Biscuit rejected the scan, after another
  Biscuit has been connected to, and when the link was lost. When the link is
  restored **no scan and no attack is started again**: only a command does that.
- `last_error`, in the answer to `get_status`: empty or a short code.
  `biscuit_refused` and `biscuit_error` stand for an error that the Biscuit
  reported; its own words can name a device, and are in the app's interface only.

### Telemetry payload

From the node's `{"v":1,...}` frame. These are all the fields there are; one that is
missing in the frame, or holds something else than a number, a word or true and false,
is left out, and so is every other field:

```json
{"v":1,"c5Connected":true,"wroomHeap":41200,"c5Heap":98300,"temperatureC":41,"wroomCpuMhz":160,"c5CpuMhz":240,"c5State":"ready"}
```

### Upload receiver state

Published only when the upload receiver is switched on (`addon/README.md`).
The receiver has no broker connection of its own: the bridge reads its
counters over the local admin socket once a minute (every 10 seconds while it
is not answering) and publishes them when they change.

```json
{
  "uploads": 41,                 // uploads held in the archive
  "observations": 123456,        // observations indexed from them
  "nodes": 2,                    // registered upload nodes
  "archive_bytes": 524288000,
  "archive_used_percent": 24.4,  // "Storage used": the archive and its index, of what
                                 // they may take together, at most 100
  "quarantined": 3,              // uploads set aside: they could not be indexed, or were
                                 // a second copy. An index that was replaced is not one
  "integrity_warnings": 0,
  "accepted_since_start": 7,     // resets to 0 when the receiver restarts
  "open_findings": 4,            // findings that nobody has settled yet; null while the
  "open_findings_high": 1,       // index cannot be read. And those of high severity
  "retention_problem": 0         // 1: the last retention run left something
                                 // undeleted that was due; null: no run yet
}
```

**Counts only, by design.** Node names, node ids, tokens, device addresses,
network names and positions are not published on these topics, and the bridge
builds the object field by field, so a field the receiver gains later is not
passed on. Home Assistant's recorder keeps the history of every entity; this
keeps that history to figures that say nothing about a person.

If the receiver stops answering (one late answer does not count, the bridge asks
again ten seconds later), answers with something the bridge does not recognise, or has
[no index](https://github.com/infamousrusty/the-cookie-jar/blob/main/receiver/README.md#when-nothing-can-be-stored) to count in, `receiver/status`
goes `offline` and the entities show as unavailable. The last numbers stay retained on the
broker but are never shown as current. Both topics sit inside the node's own subtree, so the per-node
broker rules already cover them and no ACL change is needed.

### First-seen device events (opt-in)

Off by default. With the app option `receiver_first_seen_events` on, the
receiver notes each device in an accepted upload that its index has not seen
before, and the bridge publishes one message per device, not retained. A
network whose name asks not to be mapped (`_nomap`, `_optout`) makes no event:

```jsonc
{
  "event_type": "device_detected",
  "device_key": "<20 hex digits>",      // HMAC-SHA256 of the address, per install, 80 bits
  "technology": "WIFI",
  "radio_type": "WIFI",
  "detection_category": "WIFI_ACCESS_POINT",
  "vendor_name": "Example Vendor",       // or null
  "rssi": -58,                           // whole dBm, or null
  "observed_at": "2026-10-12T00:01:00"   // when the upload says it was seen, or null
}
```

No address, network name, position or uploading node is ever in it. The key
is an HMAC under a secret kept in the receiver's data directory
(`first_seen_key.json`), so one device has the same key on this install and
an unrelated one anywhere else. At most 20 events per upload and 500 waiting
are kept; the rest are reported as one `{"event_type": "devices_omitted",
"count": N}` message. A device is "new" again once retention has deleted all
of its observations, and an upload re-indexed at start announces nothing.
Events wait in the receiver's memory until the bridge takes them, which it
does only while the broker is connected; a receiver restart drops any still
waiting, and one taken as the connection drops is lost (the bridge logs how
many).

**These events leave the receiver's retention.** Home Assistant's recorder
keeps event entity history for its own period (`purge_keep_days`, 10 days by
default), and deleting an upload in the receiver does not delete the events it
caused. That is why the option is off by default.

### Senders and new findings (opt-in)

Off by default. With the app option `receiver_home_assistant_details` on, each device
that sends to the receiver is a device in Home Assistant with the name that it has under
**Upload nodes**, and so is each of the app's own devices that is kept there, once it has
sent something:

```jsonc
// biscuit/<node_id>/receiver/senders/<id>/state, retained, when it changes
{
  "state": "connected",                      // see below
  "last_data": "2026-10-12T00:01:00+00:00",  // to the minute, or null
  "open_findings": 1,                        // those that its data has a part in
  "trackers": 0, "cameras": 0, "tools": 0,   // devices heard in the last hour,
  "trouble": 0, "air_and_sea": 0, "mesh": 0, // by the groups of the app's pages
  "home": 3, "personal": 41, "networks": 12, "unknown": 2
}
```

| `state` | What it means |
|---|---|
| `connected` | It sends live, and heard something within the last hour |
| `connected, hears nothing` | It is there, and nothing came from it for an hour. That is no proof that there is nothing: the radio may be off, or the aerial loose |
| `sent within the hour` | Not connected. Its last file or live data came within the last hour |
| `quiet` | Nothing came for more than an hour. Whether it is switched off or only has nothing to send, the receiver cannot know |
| `nothing sent yet` | It was added and has not sent anything that is still kept |
| `switched off` | An administrator does not let it send now |

"In the last hour" is by when the data came: a drive of yesterday that is uploaded now
counts now. While a device sends live, what is stored and what is only shown overlap, and the
greater of the two numbers is given, so it can be a little low.

A **new finding** is one message, not retained:

```json
{
  "event_type": "finding",
  "rule": "wifi.open-twin",
  "title": "Open network with the name of a protected one",
  "verdict": "suspicious",
  "severity": "medium", "impact": "high", "quality": "scan",
  "confidence_percent": 45,
  "sender": "Van",
  "received_at": "2026-10-12T00:01:00+00:00"
}
```

It says which rule it is and how it is rated ([Findings](findings.md)). What was seen stands on
the app's page only. A finding is announced once, when the first upload speaks for it and
if that came within the last hour: after an update brought other rules, or when the index is
made anew, nothing is announced again. At most 200 wait in the receiver's memory, and
the rest are one `{"event_type": "findings_omitted", "count": N}`.

**What it gives away.** No address, network name or position is in any of it. The names of the
senders are, so do not name one after a person if others can read your broker. Counts by the
hour say when somebody was out with a phone. Home Assistant's recorder keeps all of it for its
own period, and deleting an upload does not delete it there. That is why it is off by default.

An automation for a finding that deserves a look:

```yaml
triggers:
  - trigger: state
    entity_id: event.biscuit_node_01_receiver_finding
conditions:
  - "{{ trigger.to_state.attributes.severity == 'high' }}"
actions:
  - action: notify.persistent_notification
    data:
      title: "{{ trigger.to_state.attributes.title }}"
      message: >-
        From {{ trigger.to_state.attributes.sender }}, confidence
        {{ trigger.to_state.attributes.confidence_percent }} %. Open the app's Findings page.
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
  discovery configurations, `devices`, `connected`, `link`, `scan` and the upload
  receiver's two topics, with their current values. A broker that lost its retained messages, or a state that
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
- `node_id` has to be different for every bridge on one broker. Two with the
  same one end each other's connection again and again, and each logs `MQTT
  broker connection lost (Unspecified error); reconnecting`.
- The bridge asks for a keepalive of 30 seconds. A Mosquitto with a lower
  `max_keepalive` refuses it with `Client identifier not valid`.

## Commands (HA → node)

Published to `biscuit/<node_id>/cmd`:

| `command` | Args | Bucket | Biscuit CMD | Status |
|---|---|---|---|---|
| `discover` | — | conn | — (BLE scan) | ✅ |
| `connect` | `address` | conn | — | ✅ |
| `disconnect` | — | conn | — | ✅ |
| `release` | — | conn | — | ✅ |
| `start_wifi_scan` | `mode` = `ap`\|`sta`\|`all` | device | `CMD:scanap:` / `CMD:scansta:` / `CMD:scanall:` | ✅ confirmed |
| `start_bt_scan` | `type` = `all` (default) or [another type](command-catalogue.md#bluetooth-scanning-default-surface) | device | `CMD:sniffbt:type=<type>` | ✅ confirmed; six types read from the firmware only |
| `stop_scan` | — | device | `CMD:stopscan:` | ✅ confirmed |
| `set_min_rssi` | `value` (−120…0) | local | — | ✅ |
| `ping` / `get_status` | — | local | — | ✅ |
| `reannounce` | — | local | — | ✅ |

**What is taken as a command.** One JSON object of at most 4,096 bytes, in
UTF-8. Publish it **without the retain flag**: with the flag it is carried out
once if the bridge is connected, because the broker does not say that the flag was
set, and the copy that the broker keeps is refused at every later connection.
Every command is a flat object; nesting of more than eight levels is refused. An
empty message is ignored. Anything else is answered on `cmd/result` with `"ok":false`, `"command":null` and one of these codes, and
counted in the app's log (on the 1st, 2nd, 4th, 8th … of a kind). The commands
behind it are taken as usual.

The bridge connects with MQTT 3.1.1, so the broker does not pass on MQTT 5
properties (a response topic, for example), and none is read. The limit of 4,096
bytes is the bridge's own, applied once a message has arrived. How large a message
the broker takes at all is the broker's setting (`max_packet_size` in Mosquitto:
2 MB by default since 2.1, no limit before that; 1 MB in EMQX).

| `error` | The message was |
|---|---|
| `invalid_json` | not UTF-8, not JSON (`NaN` and `Infinity` are not), nested too deep, or with a number out of range |
| `payload_not_object` | JSON, but a number, a string, a list, `true`, `false` or `null` |
| `command_too_long` | longer than 4,096 bytes |
| `retained_not_accepted` | a retained copy that the broker had kept. It would come back at every connection, so it is never carried out. An empty retained message to the same topic removes it: `mosquitto_pub -r -n -t biscuit/<node_id>/cmd` |

Device (scan) commands require a connected Biscuit; if none is connected they
return `{"ok":false,"error":"not_connected"}`.

`release` lets go of the connected Biscuit, which takes one connection at a time,
and connects to it again after 10 minutes. It is answered `reconnect_is_off` when
the bridge does not restore links (`ble_auto_reconnect`). A `disconnect` lets go
of it for good, and ends the attempts to restore a link that was lost. Before that, and
before every `connect`, the bridge stops what it had started on the Biscuit it lets go of.
A `release` leaves it running.

A `discover` or `connect` that Bluetooth cannot carry out returns a short
code, never the library's message (which can hold a device address):
`no_bluetooth_adapter` or `bluetooth_unavailable` (the host's Bluetooth; also
shown as the `BLE-01` set-up finding), `device_not_found`, `connect_timeout`
or `bluetooth_failed`. A command for the Biscuit can come to `link_lost` (the
link ended while it was being sent; it may or may not have arrived) or
`command_not_sent` (the link stands, but did not take it). A fault in the bridge itself returns `internal_error`;
its detail is in the app's log only.

**Full catalogue.** Any documented command can be run by catalogue key:
`{"command":"run","key":"scan_all"}` (see `command-catalogue.md`). Unknown
keys and commands are refused — the bridge emits only the commands of its catalogue
and never automates attacks. Every command that is more than listening is written to
the [audit log](audit-log.md), whether it was sent or refused.

**What is accepted here is what is for everyone:** the commands that listen and
capture nothing, and every stop. Everything else is refused and audited, on every
connection profile and whatever it carries: an attack with
`{"ok":false,"error":"attack_not_accepted_over_mqtt"}`, and a command that
transmits, manages the Biscuit or captures handshakes or packets with
`{"ok":false,"error":"not_accepted_over_mqtt"}`. The bridge cannot check who may
publish here, and on the Mosquitto app anything that can log in can (it treats
every login as a superuser and applies no access list), so nothing in the message
says who sent it. The same commands run from the app's own interface
([who may use a command](command-catalogue.md#who-may-use-a-command)).

An automation that used to publish one of these calls the integration's action
instead:

```yaml
actions:
  - action: the_cookie_jar.run_command
    data:
      device_id: <the Biscuit's device>
      key: wardrive
```

It is the same command for a Biscuit the integration reaches. A Biscuit on the
app's own Bluetooth has no such way in: start these from the app's page.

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

- `homeassistant/sensor/biscuit_<node_id>/last_bt_observation/config` — "Last BT
  observation": when a Bluetooth device was last heard, the `ts` of the message.
- `homeassistant/sensor/biscuit_<node_id>/last_wi_fi_ap/config` — "Last Wi-Fi AP":
  the same for an access point.
- `homeassistant/sensor/biscuit_<node_id>/connected/config` — "Connected Biscuit".
- `homeassistant/sensor/biscuit_<node_id>/biscuit_link/config` — "Biscuit link", from the
  `link` topic.
- `homeassistant/sensor/biscuit_<node_id>/scan/config` — "Scan state".
- `homeassistant/sensor/biscuit_<node_id>/broker_connection/config` — "Broker
  connection" (diagnostic): `tls-mutual`, `tls`, `local` or `plain`, from the
  `connection` topic.
- `homeassistant/binary_sensor/biscuit_<node_id>/link/config` — "Node link"
  (connectivity, driven by the LWT `status` topic).

The two "last" sensors are off until you switch them on, on the device's page. They
say nothing about what was heard, because Home Assistant's recorder keeps every state
and every attribute of an MQTT entity. What was heard is on the `observation` topics
and in the app's Live results. Up to 1.0.0-alpha.9 two other entities (`bt` and `ap`
instead of the names above) showed it: the bridge withdraws them on every connect with
an empty retained message. To have a name on a dashboard all the same, define a
sensor of your own on the `observation` topic, and leave it out of the recorder.
Home Assistant still keeps that sensor's last value in `.storage/core.restore_state`,
and so in a backup.

While a sensor on one of those topics is on, Home Assistant's diagnostics of the MQTT
integration or device have the last ten messages of the topic in them, with names and
addresses as they were published: do not attach such a file to a public report.

**Entity ids.** Each configuration asks for an id that does not depend on the names:
`biscuit_`, the node id and the last part of the names above, in small letters and
with `_` for everything else. Node `node-01` gets `sensor.biscuit_node_01_scan`,
`binary_sensor.biscuit_node_01_link` and `sensor.biscuit_node_01_receiver_uploads`.
Home Assistant uses it for a new entity only: one that it already has keeps its id.
One that was gone in between, as the receiver's are while it is switched off, comes
back with the id above, whatever id it had.
The examples in `homeassistant/` use these ids, and a test compares them with a real
Home Assistant.

With the upload receiver switched on, the bridge also announces a second
device, "<node name> upload receiver", linked to the node's device:

- `homeassistant/binary_sensor/biscuit_<node_id>/receiver_running/config` —
  "Running" (the receiver answered the last poll with its counters).
- `homeassistant/binary_sensor/biscuit_<node_id>/receiver_retention_problem/config`
  — "Retention problem" (diagnostic). On when the receiver's last retention
  run did not finish, so that an automation can raise an alert: data kept past
  its period is the one condition here that is an obligation, not a statistic.
- `homeassistant/sensor/biscuit_<node_id>/receiver_<key>/config` for `uploads`,
  `observations`, `nodes`, `archive_bytes`, `archive_used_percent`,
  `open_findings`, `open_findings_high`, and as
  diagnostics `quarantined`, `integrity_warnings` and `accepted_since_start`.

The sensors are available only while both the bridge and the receiver are up.
With the receiver switched off, the bridge publishes an empty retained message
to each of these topics and to the two state topics on every connect, which
removes the entities an earlier configuration left in Home Assistant.

While the receiver reports first-seen events on, the bridge also announces
`homeassistant/event/biscuit_<node_id>/receiver_first_seen/config`, an `event`
entity "New device seen" with the event types `device_detected` and
`devices_omitted`, available under the same two conditions. When the receiver
reports them off, the bridge withdraws it with an empty retained message.

While the receiver reports senders and findings on, the bridge announces

- `homeassistant/device/biscuit_<node_id>/sender_<id>/config`: a sender with all its
  sensors in one message (Home Assistant's *device discovery*), linked to the receiver's
  device, and
- `homeassistant/event/biscuit_<node_id>/receiver_finding/config`: the `event` entity
  "New finding" with the event types `finding` and `findings_omitted`.

An entity of a sender gets its id from the sender's name, such as `sensor.van_networks`.
A sender that was removed, all of them when the option or the receiver is switched off, are
withdrawn with empty retained messages. The bridge may not read discovery topics, so it
remembers in `/data/senders-announced.json` what it has announced. One of the app's own devices
that has not been heard since the app started stays announced for 30 days.

Route 1 (ESPHome) nodes create their own entities via the native API; the MQTT
discovery entries above are produced by the Route 2 (BLE↔MQTT) bridge.
