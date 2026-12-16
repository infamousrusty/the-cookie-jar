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
Assistant's proxies are shown in the app and controlled from that one
interface, over an authenticated channel, without weakening the attack
interlocks ([ADR-0005](0005-attack-command-gating.md)) or the rule that
attack commands are refused over MQTT
([ADR-0014](0014-tiered-broker-connection-for-a-standard-install.md), owner
decision 3).

## Decision drivers

- The channel must authenticate both ends without a new credential for the
  operator to create, store or rotate.
- No new way to run an attack. The interlocks stay where they are.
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
- **The command surface is the passive one only.** `biscuit_recon/command`
  accepts exactly the three device commands of the shared core
  (`start_bt_scan`, `start_wifi_scan`, `stop_scan`), planned by the core's own
  `plan()` with the master switch and the terms acceptance forced off. A
  catalogue `run`, and so every attack, is refused by the integration before
  it reaches the planner, and refused again by the app before it is sent.
  Attacks stay where ADR-0005 and ADR-0015 put them: the integration's
  `run_command` action, behind its three interlocks.
- **The state is reduced at the source.** `biscuit_recon/devices` returns, for
  each Biscuit, its device id, title, address, firmware, link and health
  fields, scan state and observation counts. The proxy is named without its
  hardware address. What the Biscuit observed (`last_bt`, `last_ap`) is not
  sent. The app reduces the answer again to fields of known types.
- **No new listener.** The app makes an outbound connection on the host's
  internal network; its interface still answers the ingress gateway only.

### Why not the others

- **MQTT** would carry the commands over a broker that, on a standard install,
  every client reaches with the same superuser login (finding of PR 79). The
  integration would also depend on Home Assistant's MQTT integration being set
  up, and the state would be visible to every broker client.
- **REST** cannot call a WebSocket-only command and offers no way to read a
  reduced state: the app would read whole entity states, including the
  observation sensors' attributes, and would call `run_command`, the action
  that can run an attack.
- **A listener on the app** adds a port, a credential for the integration to
  hold, and a second trust boundary.

### Consequences

- Good: Biscuits behind proxies show and scan in the app on a host with no
  Bluetooth adapter. One interface operates both paths.
- Good: no credential to manage; access ends when the app is removed.
- Good: two independent refusals of anything but a passive device command.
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
- Security impact: positive overall. The integration's offensive path is
  unchanged; the app gains a passive control path with two refusals and a
  reduced, typed state.

## More information

- `custom_components/biscuit_recon/websocket.py`: the two commands.
- `bridge/biscuit_bridge/ha_devices.py`: the app's client.
- `bridge/biscuit_bridge/webui_app/server.py`: `api/control/devices`.
- Home Assistant developer docs, "App communication": the Core WebSocket
  proxy at `/core/websocket` on host `supervisor`, authenticated with
  `SUPERVISOR_TOKEN`, enabled by `homeassistant_api: true`.
- Supervisor `supervisor/api/proxy.py`: the proxy refuses command types under
  `supervisor/` and `hassio/`; everything else is forwarded.
- Home Assistant `homeassistant/components/hassio/__init__.py`: the
  Supervisor's user is created in the administrators group.
- Refines [ADR-0011](0011-integration-as-proxy-transport.md), whose open
  question it answers.
