---
status: accepted
date: 2026-12-16
deciders: infamousrusty
---

# 0016. Reach Biscuits behind Bluetooth proxies from the app through Home Assistant's WebSocket API

## Context and problem statement

A Biscuit behind an ESPHome Bluetooth proxy can only be reached by Home
Assistant Core's Bluetooth stack, so the `biscuit_recon` integration holds
that connection ([ADR-0004](0004-proxy-node-custom-integration.md),
[ADR-0011](0011-integration-as-proxy-transport.md)). The app has its own
Bluetooth transport, which on a host without an adapter (a virtual machine,
for example) finds nothing. The operator then sees no Biscuit in the app's
interface, although Home Assistant is connected to one.

ADR-0011 left open how the app's interface drives a Biscuit that only the
integration can reach. The owner asked (2026-12-16) that Biscuits behind Home
Assistant's proxies are shown in the app and **controlled as fully as the
integration controls them**, from that one interface, over an authenticated
channel. The owner's reasoning: the integration and the app are two halves of
one platform, installed by the same operator on the same Home Assistant
machine; a Biscuit the operator can fully drive through the integration gains
nothing from a second, narrower control surface in the app. The safeguard is
the attack interlocks, not an artificial wall between the two interfaces, so
the interlocks stay and the wall goes.

This supersedes the first form of this decision, in which the app's channel
carried the passive device commands only. It does not weaken the attack
interlocks ([ADR-0005](0005-attack-command-gating.md),
[ADR-0015](0015-passive-scan-buttons-on-the-biscuit-recon-device.md)) or the rule that attack commands are
refused over MQTT
([ADR-0014](0014-tiered-broker-connection-for-a-standard-install.md), owner
decision 3).

## Decision drivers

- The channel must authenticate both ends without a new credential for the
  operator to create, store or rotate.
- Full parity with the integration: every catalogue command, offensive ones
  included, is reachable from the app's interface.
- No new way to run an attack, and no second, weaker gate. An attack is
  authorised by exactly the interlocks ADR-0005 and ADR-0015 define, enforced
  in one place.
- Least data: the app needs each Biscuit's state, not what it observed.
- No new listener or port. The app's interface stays ingress-only.
- Must work on a stock install (the Mosquitto app, a VM with no adapter).

## Considered options

1. **Home Assistant's WebSocket API through the Supervisor's proxy.** The
   integration registers two admin-only WebSocket commands. The app connects
   to the Supervisor's Core WebSocket proxy (`/core/websocket` on the host
   name `supervisor`, plain WebSocket on the host's internal network, the
   only way the Supervisor serves it) with the token the Supervisor issued
   to its container (`homeassistant_api: true`).
2. **MQTT.** The integration publishes each Biscuit's state and subscribes to
   a command topic; the app's bridge does the reverse.
3. **Home Assistant's REST API.** The app calls the existing
   `biscuit_recon.*` actions and reads entity states.
4. **A listener on the app** that the integration calls.

## Decision outcome

Chosen option: 1, the WebSocket API through the Supervisor.

- **Authentication on both ends is the platform's.** The Supervisor accepts
  the connection only from an app whose manifest declares
  `homeassistant_api` and that presents the token issued to it; Home
  Assistant then runs the command as the Supervisor's user, an
  administrator. Both commands require an administrator
  (`websocket_api.require_admin`), so a non-admin Home Assistant user cannot
  use them either. Nothing new is generated, stored or shown.
- **The command surface is the full catalogue, through one gated path.**
  `biscuit_recon/command` names a catalogue `key`, with optional `args` and
  `confirm`, and routes it through the integration's own `async_run_command`
  — the same path the `biscuit_recon.run_command` action and the device
  buttons use. The three interlocks apply exactly as they do there: an
  offensive command runs only when the first-run terms are accepted, the
  `attacks_enabled` master switch is on, and a `confirm` echoes the command
  key; every attempt, allowed or refused, is audited. The app is a second
  **admin** surface on the same machine, not a second, weaker path: it adds
  no gate of its own and removes none. A refusal carries the shared core's
  own token (`terms_not_accepted`, `attacks_disabled`,
  `attack_requires_confirm`, `unknown_key`, `args_required`, …), never
  exception text.
- **The app's interface mirrors the gate, it does not replace it.** The
  Devices view offers the offensive commands only for a Biscuit whose master
  switch is on (`attacks_enabled` on each device summary), and asks for a
  two-step confirmation that sends the `confirm` echo. These are affordances;
  the authority is the integration's gated path, which checks all three
  interlocks again whatever the app sends.
- **The state is reduced at the source.** `biscuit_recon/devices` returns, for
  each Biscuit, its device id, title, address, firmware, link and health
  fields, scan state, observation counts and whether its attack master switch
  is on. The proxy is named without its hardware address. What the Biscuit
  observed (`last_bt`, `last_ap`) is not sent. The app reduces the answer
  again to fields of known types.
- **No new listener.** The app makes an outbound connection on the host's
  internal network; its interface still answers the ingress gateway only.

### Why not the others

- **MQTT** would carry the commands over a broker that, on a standard install,
  every client reaches with the same superuser login (finding of PR 79), and
  attacks are refused over MQTT by owner decision 3. The integration would
  also depend on Home Assistant's MQTT integration being set up, and the state
  would be visible to every broker client.
- **REST** cannot call a WebSocket-only command and offers no way to read a
  reduced state: the app would read whole entity states, including the
  observation sensors' attributes. It could call `run_command`, but only one
  command per HTTP round-trip and with no typed, reduced device list.
- **A listener on the app** adds a port, a credential for the integration to
  hold, and a second trust boundary.

### Consequences

- Good: Biscuits behind proxies show and are fully driven from the app on a
  host with no Bluetooth adapter. One interface operates both paths with the
  same capabilities.
- Good: one gate, in one place. The interlocks are defined and enforced by the
  integration's `async_run_command` (and, for the app's own Biscuit, the
  runner's `plan`); the app cannot widen or narrow them.
- Good: no credential to manage; access ends when the app is removed.
- Neutral / trade-off: the app now presents the offensive commands. It does so
  only behind the master switch and a confirmation, and every attempt is
  audited by the integration exactly as the action path is. The audit record
  does not distinguish the app from the action, which is acceptable: both are
  the operator acting as an administrator on the same machine.
- Bad / trade-off: `homeassistant_api: true` lets the app call any Home
  Assistant API as an administrator. The app is the operator's own code,
  already trusted with the Bluetooth stack and the broker, and the token never
  leaves its container, but a compromise of the app now reaches Home
  Assistant. The Supervisor's security rating does not change for this
  option (`supervisor/apps/utils.py`, `rating_security`). The bridge uses the
  token for the two commands only and never logs it.
- Bad / trade-off: the Supervisor's proxy runs commands as its own
  administrator user. Unreleased Supervisor code
  (`CORE_APP_SOCKET_MIN_VERSION = "TBD"`) will bind a Core socket per app;
  if that identity is not an administrator, the commands will answer
  `unauthorized`. The interface reports exactly that, so it will be seen.
- Bad / trade-off: one more WebSocket connection to Core while the app is
  running. The bridge holds one connection, opened on first use and reopened
  after a failure, and sends one request at a time.
- Security impact: neutral-to-positive. No new way to authorise an attack is
  created: the app routes through the integration's existing gated path, so
  the offensive capability is neither widened nor given a weaker entry. The
  app gains a full control path with a reduced, typed state and the platform's
  own authentication.

## More information

- `custom_components/biscuit_recon/websocket.py`: the two commands;
  `biscuit_recon/command` routes through `async_run_command`.
- `custom_components/biscuit_recon/__init__.py`: `async_run_command`, the one
  gated path (the interlocks and the audit log).
- `bridge/biscuit_bridge/ha_devices.py`: the app's client.
- `bridge/biscuit_bridge/webui_app/server.py`: `api/control/devices` (the
  Home Assistant path and the app's own-Bluetooth path, both full-catalogue).
- Home Assistant developer docs, "App communication": the Core WebSocket
  proxy at `/core/websocket` on host `supervisor`, authenticated with
  `SUPERVISOR_TOKEN`, enabled by `homeassistant_api: true`.
- Supervisor `supervisor/api/proxy.py`: the proxy refuses command types under
  `supervisor/` and `hassio/`; everything else is forwarded.
- Home Assistant `homeassistant/components/hassio/__init__.py`: the
  Supervisor's user is created in the administrators group.
- Refines [ADR-0011](0011-integration-as-proxy-transport.md), whose open
  question it answers; keeps [ADR-0005](0005-attack-command-gating.md) and
  [ADR-0015](0015-passive-scan-buttons-on-the-biscuit-recon-device.md) as the only attack gate.
- Amended by [ADR-0027](0027-capture-a-biscuits-raw-lines-from-the-app.md)
  (recording raw lines) and by
  [ADR-0028](0028-list-what-a-biscuit-hears-in-the-app.md): what a Biscuit
  observed is now sent too, by a command of its own. The device list still
  carries counts only.
- Amended by [ADR-0035](0035-listen-for-several-things-in-turns.md): requests now
  run side by side on the one connection, and the device list carries what the
  Biscuit said went wrong last, with addresses replaced.
- Since alpha.11 the app reaches the Supervisor's proxy through the socket that the
  Supervisor puts into its container (`SUPERVISOR_SOCKET`,
  [supervisor 7463][sup-sockets]; read in the source of 2026.11.1, 2026.12.0 and
  2026.12.4), and as described above where there is none. The Supervisor means to
  withdraw the token and the network way, and tells developers of apps that still use
  them ([supervisor 7476][sup-tcp]); neither names a date for apps. A second socket, of Core's own, is announced
  (`HOMEASSISTANT_API_SOCKET`), but no released Core listens on it
  (`CORE_APP_SOCKET_MIN_VERSION` is still "TBD"), so the app does not use it: whether
  a caller on it is the Supervisor's user, which the integration takes this app by,
  can only be tested then.

[sup-sockets]: https://github.com/home-assistant/supervisor/pull/7463
[sup-tcp]: https://github.com/home-assistant/supervisor/pull/7476
