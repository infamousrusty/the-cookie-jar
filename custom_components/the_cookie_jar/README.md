# The Cookie Jar — its part in Home Assistant

This integration is the half of [The Cookie Jar](../../README.md) that runs inside
Home Assistant. It connects to Biscuits over Home Assistant's **own Bluetooth
stack**, so a Biscuit is reachable through **any ESPHome Bluetooth proxy** (with
active connections) **or** a local adapter, and gives each one a device, entities
and actions. The Home Assistant host does **not** need a Bluetooth adapter.

The other half is the app (add-on), with the interface, the uploads, the map and
MQTT. It installs this integration and keeps it up to date.

Both use the same tested core (parser, command catalogue, attack gating, data
minimisation); the copy under `core/` is kept byte-identical to
`bridge/biscuit_bridge/` by `scripts/sync_core.sh` and a drift test.

## Why Home Assistant needs a part of its own

Active connections through ESPHome Bluetooth proxies are brokered inside Home
Assistant. An app runs in a container of its own and cannot use them. This
integration uses
`bluetooth.async_ble_device_from_address(..., connectable=True)` +
`bleak_retry_connector.establish_connection`, which take the best path (adapter
or proxy) by themselves.

## Install

- **Home Assistant OS:** install the app. It puts this integration into Home
  Assistant, says when a restart is due and leads to adding your Biscuit. See the
  [quick start](../../docs/quickstart.md).
- **Home Assistant without apps (Container):** add this repository to the
  Marketplace (HACS before Home Assistant 2026.11) and download **The Cookie
  Jar**, or copy the folder `the_cookie_jar` from a release's
  `the-cookie-jar-integration-<version>.zip` into the `custom_components` folder
  of your configuration. Then restart Home Assistant and add The Cookie Jar
  under **Settings → Devices & services**. You have everything below, without the
  app's interface.

It needs Home Assistant's Bluetooth integration and at least one Bluetooth source:
an ESPHome proxy with active connections, or a local adapter.

The folder holds a file `.installed-by-the-app.json` when the app looks after it.
Do not edit such a copy: the app puts its own back at its next start.

### Coming from Biscuit Recon

That was this integration's name before 1.0.0-alpha.10. Add The Cookie Jar while the
old one is still set up: it offers to take each Biscuit over, with its entity ids,
history and options. Do not delete your Biscuits first, not even where the
Marketplace asks for it because the name has changed. The
[quick start](../../docs/quickstart.md#coming-from-biscuit-recon) has the steps,
with and without the app, and what to change in automations.

## Use

- **Discovery:** a Biscuit in range of an adapter or an **active** proxy appears
  under Settings → Devices & Services → Discovered. Add it; it becomes a device with
  Link and Scan state sensors, a **Last seen** and **Connection path** diagnostic, a
  **Connectivity** binary sensor, buttons to start a Bluetooth or Wi-Fi scan and to
  stop one, and one to [release the Biscuit](#staying-connected). Two more sensors
  are [off by default](#what-was-heard-last).
- **Commands:** call the `the_cookie_jar.run_command` action with the target
  device and a catalogue `key` (e.g. `scan_all`, `sniffbt`), with optional
  `args` such as `type=airtag` or `channels=1,6,11`. For Bluetooth scans the
  `the_cookie_jar.start_bt_scan` action offers the scan type as a dropdown: `all`,
  `airtag`, `flipper`, `flock`, `axon`, `meshtastic`, `findmy`, `samsung`, `meta`,
  `nyanbox`, `biscuit` or `ibeacon`. The last six were read from firmware v1.7.52;
  firmware that does not know a type runs the general scan instead.
  `stop_scan` stops a scan. See [After adding a Biscuit](#after-adding-a-biscuit).
  Everybody who can sign in to Home Assistant may start the scans that only listen,
  and may stop every one. Commands that transmit, capture handshakes or packets,
  manage the Biscuit or attack need an **administrator**. An automation counts as
  one; a script runs as the person who started it
  ([who may use a command](../../docs/command-catalogue.md#who-may-use-a-command)).
- **Options:** per device — `attacks_enabled` (default off), **region** (terms
  of use), MAC handling (data minimisation), RSSI floor, and whether to
  [stay connected](#staying-connected) (default on).
- **In The Cookie Jar app:** every Biscuit set up here also shows under
  **Control, Devices** in the app's interface, with its link, scan state and
  counts, and can be driven as fully as through this integration — the whole
  command catalogue, offensive commands included. The app uses the WebSocket
  commands this integration registers: `the_cookie_jar/devices` and
  `the_cookie_jar/command`, those under `the_cookie_jar/observations` for what a
  Biscuit has heard lately, and those under `the_cookie_jar/capture` for the capture
  tool. All need a Home Assistant administrator, and `the_cookie_jar/command`
  routes each command through this integration's own `async_run_command`, so the three attack interlocks (terms accepted, master
  switch, per-command confirm) and the audit log apply exactly as they do to
  the `run_command` action. The app is a second admin surface, not a weaker
  path
  ([ADR-0016](../../docs/architecture/decisions/0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)).
  When the app and this integration are of versions that do not go together, Home
  Assistant's Repairs say which one to update.

In the default **hashed** MAC mode an observed Bluetooth address is shown as a
keyed hash. The key is a random 32-byte secret created for each Biscuit when it
is first set up and kept in the config entry; it is never shown, logged or put
in diagnostics. Removing a Biscuit and adding it again creates a new key, so
pseudonyms from before no longer match (that is how to rotate it).

The **RSSI floor** leaves out what is heard more weakly, whatever it is. That is new
for Wi-Fi clients and for access points, so their counts can be lower than before
with the same floor.

## After adding a Biscuit

A claimed Biscuit is connected within seconds, and it reports nothing until it is told
to scan. So right after set-up the diagnostics download has empty `counts`. That is the
expected state, not a fault. *Scan state* is `unknown` then: a Biscuit does not say what
it is doing, so this shows what it was last told over the present connection.

The device page has three buttons for scans:

| Button | Sends | Effect |
| --- | --- | --- |
| **Start Bluetooth scan** | `sniffbt_all` | *Scan state* becomes `sniffbt_all` and its count of Bluetooth devices rises |
| **Start Wi-Fi scan** | `scan_all` | *Scan state* becomes `scan_all` and its counts of access points and clients rise |
| **Stop scan** | stop | *Scan state* returns to `idle` |

*Scan state* is `unknown` again when the connection was lost, since the Biscuit may
well be scanning on, and when the Biscuit refused a scan. `idle` means that it was told
to stop. The counts are attributes of *Scan state*. A press on a Biscuit that is not connected
connects first; one that cannot be reached fails and says why. A fourth button,
**Release for 10 minutes**, is for [the phone app](#staying-connected).

What the scans hear is in The Cookie Jar app, under **Live results**.

### What was heard last

*Last BT observation* and *Last Wi-Fi AP* are off until you switch them on, on the
Biscuit's device page. Their state is the time something was last heard. What it was
(name, identifier or network address, signal) is in their attributes until the next
one is heard, for everybody who can see the entity. Home Assistant's recorder keeps
the time and leaves the attributes out, so by themselves neither the history nor a
backup says what was heard. What reads the attributes can still keep them:

- another integration that copies states elsewhere, such as InfluxDB;
- an automation, in its trace, which Home Assistant writes to disk when it stops
  (`trace:` with `stored_traces: 0` in the automation prevents that);
- an action that is given one, such as a notification: the recorder keeps what an
  action was called with.

Up to 1.0.0-alpha.9 the state was the identifier or the network's name. A Biscuit from
then keeps both sensors switched on, with their ids. A card or an automation that used
the state reads the attribute instead, as the card "Heard last" does in the
[example dashboard](../../homeassistant/dashboards/recon.yaml):

```jinja
{{ state_attr('sensor.biscuit_last_wi_fi_ap', 'ssid') }}
```

What the history has from before goes by age, or
[at once with one action](../../docs/legal-compliance.md#history-from-before-100-alpha10).

The buttons offer passive scans only and cannot run an attack
([ADR-0015](../../docs/architecture/decisions/0015-passive-scan-buttons-on-the-biscuit-recon-device.md)).
Every other catalogue command is an action call, from **Developer tools →
Actions**, an automation or your own dashboard button:

```yaml
action: the_cookie_jar.run_command
data:
  device_id: <pick the Biscuit in the UI>
  key: scan_ap   # any key from docs/command-catalogue.md
```

`the_cookie_jar.stop_scan` with the same `device_id` stops it. Enabling attacks
in the options changes none of this: it only arms the interlocks for the
attack keys, which still need a `confirm` on every call.

`sniff_pmkid_d` and `sniff_pmkid_dl` are attack keys too, since they send
deauthentication frames. They used to run as ordinary scans, so an automation
that uses one needs attacks enabled, the terms accepted and
`confirm: sniff_pmkid_d` (or `sniff_pmkid_dl`) added to its data.

What a scan finds beyond access points, clients and Bluetooth devices (probe
requests, disconnect frames, Flock cameras and the like) is listed in the app's
**Live results** and creates no entity.

## Staying connected

The integration connects to a Biscuit by itself: when Home Assistant has started, when
the Biscuit comes back into range or is switched on, and when the link was lost. That
takes a few seconds from the moment that an adapter or an active proxy hears it. Home
Assistant does not wait for it when it starts. Only the link comes back by itself. No
scan is started; one that the Biscuit was still running goes on being heard.

A Biscuit accepts **one connection at a time**. While Home Assistant has it, the phone
app cannot connect, and whoever has it keeps it: Home Assistant takes it from nobody.
Only The Cookie Jar app on the same Bluetooth adapter shares the connection with Home
Assistant. Whichever of the two lets go first then ends it for both.

- **To use the phone app now and then**, press **Release for 10 minutes** on the device
  page. Home Assistant lets go, and leaves the Biscuit alone for that time. If the phone
  is still connected after that, Home Assistant waits until it is not. A command that is
  sent to the Biscuit meanwhile takes it back. A restart of Home Assistant and a change
  of the Biscuit's options end the ten minutes too.
- **To use it most of the time**, switch off **Stay connected to the Biscuit** in the
  Biscuit's options. Home Assistant then connects to send a command, and does not
  connect again when that link ends.

Before Home Assistant lets go of a Biscuit for good (it stops, or the Biscuit's options are
saved, or it is renamed or removed), it stops the scan or the attack that was started on
it. If the Biscuit does not confirm that, the log says that it may still be running. After
a change of the options the stop is sent again as soon as there is a connection. **Release
for 10 minutes** leaves it running.

When it cannot connect, it waits longer after each failure, from a few seconds up to
about a minute, for as long as the Biscuit is heard. The log says so once, and again only when
the reason changes ([ADR-0038](../../docs/architecture/decisions/0038-the-integration-keeps-the-link.md)).

## Device health & diagnostics

Per-node health is surfaced through Home Assistant's own mechanisms, which
matters for proxy-only deployments that need to see when a Biscuit drops:

- a **Connectivity** binary sensor (`device_class: connectivity`): on while the
  Biscuit is connected, off when it is not. A link that was lost has 45 seconds to come
  back first, so that an automation does not fire for one that does. A Biscuit that says
  nothing is still connected: an idle one has nothing to say;
- **Link**, which shows every loss at once: `connected` or `disconnected`;
- **Last seen** (timestamp) and **Connection path** (proxy vs local adapter, and
  which scanner) diagnostic sensors. *Scan state* and the observation sensors become
  `unavailable` when *Connectivity* goes off;
- a redacted **diagnostics** download from the device page. Device identifiers
  and the names observed devices and networks give themselves are personal
  data and are redacted, in every MAC mode, and any hardware address left
  inside another value (the proxy's own, in the scanner name) is removed.

Everything a Biscuit sends is treated as untrusted. A line longer than 2,048
bytes is dropped whole, entity state is written at most once a second while a
scan streams results (the first result immediately), and a repeated
`TIME:REQUEST:` is answered at most once every 10 seconds. The health
attributes count `dropped_lines` and `line_errors`, and `last_error` is a code:
`biscuit_refused` or `biscuit_error`, or `stop_not_confirmed` when a scan or an attack may
still be running after the connection was closed. What the Biscuit said about an error can
name a network or a device, so only the app's interface shows it.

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
  `esphome/cookie-jar-node.yaml` is passive by design.
- **cannot connect**: a connectable scanner hears it and the connection failed.
  Disconnect the phone app (a Biscuit accepts one central at a time) and check
  the proxy has a free connection slot; the log has the reason.

After set-up the same classification is the `reachability` attribute of the
**Connectivity** binary sensor (`connectable`, `passive_only`, `not_seen`). It says how
the Biscuit is heard now; one that is connected is `connectable`. While it is released,
or **Stay connected to the Biscuit** is off, it is from the last change of the link.

The **Link** sensor is `connected`, `disconnected`, or `pending` after **Release for 10
minutes**: the Biscuit has been left to its phone app or another program and is not back
yet. It is connected again as soon as whoever took it has let go of it, and after the ten
minutes at the latest.

## Remove

1. Under **Settings → Devices & services → The Cookie Jar**, delete each Biscuit (the
   three-dot menu beside it). Home Assistant lets go of it, and its device, entities and
   key go with it. The Biscuit itself is not changed.
2. If the app installed this integration, set its option `integration` to `remove` and
   restart the app. If you did, uninstall it in the Marketplace, or delete the folder
   `custom_components/the_cookie_jar`.
3. Restart Home Assistant.

Two files stay in the configuration folder, because they are records: `biscuit-audit.log`
and `biscuit-acceptance.jsonl`. Delete them yourself if nothing obliges you to keep
them. If somebody had changed the integration's files, the app has kept up to three
changed copies in the folder `.the_cookie_jar`. Delete that folder too. What else is
kept, and for how long, is in [the table of what is stored](../../docs/legal-compliance.md#what-is-stored-where-and-for-how-long).

## Attacks (three-interlock gated)

Offensive commands are gated by **three interlocks**, all required:

1. **First-run terms acceptance** — a one-time, per-device legal acknowledgement
   recorded in a permanent, tamper-evident ledger. Enabling *attacks* in the
   device options routes you through the terms step for your region.
2. **Master switch** (`attacks_enabled`, default off) — cannot be armed without
   (1).
3. **Per-command confirmation** — the service call must carry `confirm` equal to
   the command key (e.g. `atk_rickroll`), every time.

Every command that attacks, transmits, captures handshakes or packets, or manages
the Biscuit is written to `biscuit-audit.log` in the HA config directory, sent or
refused, and so is every acceptance ([the audit log](../../docs/audit-log.md)). The
HA log shows the attacks and the acceptances by default, the others when the
integration's logger is set to information. The acceptance ledger is
`biscuit-acceptance.jsonl`. See
[`../../docs/legal-interlock.md`](../../docs/legal-interlock.md),
`../../docs/command-catalogue.md`, and `../../docs/legal-compliance.md`.
Offensive commands are for equipment you own or are explicitly authorised to
test.
