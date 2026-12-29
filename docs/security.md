# Security design & threat model

Security-first, defence in depth. The guiding principle from the firmware
analysis: **treat every Biscuit node as an untrusted host** (no Secure Boot, no
flash encryption, unsigned OTA) and **do not use the ESP-NOW mesh's shared key
as a trust boundary**. The controller↔node trust boundary is the TLS broker /
encrypted API, with per-node credentials.

One recorded exception: an app on the same host as the stock Mosquitto broker
app may use that broker without TLS (the `homeassistant` connection profile,
[ADR-0014](architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md)).
That profile is Home Assistant's documented mechanism and needs no set-up. It
is **not** defence in depth at the transport layer: it trusts the host's
internal network. It is never a default, never the result of an upgrade, and
its remaining risks are listed in section 4. The `tls` profile is the one that
meets every requirement here without qualification.

A second, narrower exception, by the owner's decision of 2026-12-16: plain
MQTT to the operator's own broker on this host or the local network, by a
hidden opt-in (`mqtt_plain_text`, ADR-0014 owner decision 4). It is weaker
than `homeassistant` when the broker is on another machine, and is recorded
with its own risks in section 4.

## 1. Assets

- Observation data (device MACs, RSSI, names, GPS) — personal data; confidential.
- The controller (HAOS) and its automations.
- Node credentials (MQTT creds, TLS keys, API/OTA keys).
- The command path (prevent unauthorised control of nodes).

## 2. Trust boundaries

| Boundary | Control |
|---|---|
| Node ↔ broker, `tls` profile | MQTT over **TLS 1.2+**, per-node username + **mutual TLS** (client cert), per-node **ACL** limiting each node to `biscuit/<its id>/#` |
| App ↔ the host's own broker, `homeassistant` profile | **No transport protection.** Plain MQTT that cannot leave the host: the broker is the one the Supervisor's service registry names, registered by an allow-listed app, at an address checked to be inside `172.30.32.0/23` on every attempt. Identity is the Supervisor's shared service account unless the operator gives the app its own. The Mosquitto app applies no access list: every login can read and write every topic. Only the commands for everyone are accepted across this boundary, as over MQTT on any profile (section 3) |
| App ↔ the operator's own broker, plain MQTT (`mqtt_plain_text`) | **No transport protection, and it can cross the local network.** Only by an explicit, hidden opt-in. Every address the broker resolves to must be on this host or a local network (RFC 1918, link-local, IPv6 unique-local), checked and pinned before every attempt; an internet address is refused. Identity is the node's own login, sent in clear. Only the commands for everyone are accepted across this boundary |
| App ↔ Supervisor | A socket that the Supervisor puts into this app's container and by which it knows who is asking; where there is none, HTTP on the host's internal network with the app's own token (section 3). Used for two reads (`GET /services/mqtt` and, for the Supervisor's version, `GET /info`) and, once, to show the app in the sidebar (`POST /addons/self/options`). No Supervisor API role |
| App ↔ Home Assistant's API | Through the Supervisor, the same two ways. Either has an administrator's rights in Home Assistant (`homeassistant_api`). The app uses a fixed set of calls: the Biscuits, the version of its integration, how many Biscuits are set up in it, its notifications, its list of serial ports, what its Bluetooth hears while an administrator looks for boards, an entry for the integration when a board needs it and there is none, and the restart an administrator presses for |
| App ↔ a board on a cable | The operator names the port in `board_ports`, and the Supervisor gives the app that device and no other. What the board prints is untrusted input: read by line, bounded in length, checked for each field |
| App ↔ a board behind Home Assistant | The integration opens the link and passes lines. It sends only what is on a list of its own of what receives, whatever the app asks, and only for an administrator. **The link itself is as open as the board makes it**: these consoles ask for no pairing ([ways in](devices/transit.md#the-relay-in-home-assistant)) |
| App ↔ Home Assistant's configuration folder | Mapped for writing, because the Supervisor maps it whole or not at all. An **AppArmor profile** closes it to every process in the container except the installer, which reaches three paths in it: the integration's own folder, the app's `.the_cookie_jar`, and `custom_components` itself to put the integration in. It cannot read `secrets.yaml` or `.storage` |
| App ↔ the host's system bus | For the host's own Bluetooth adapter (`host_dbus`). The AppArmor profile allows BlueZ and no other service, where the bus enforces such rules (section 4) |
| App ↔ USB | One device, the one in the option `radio_stick`, and only if an administrator has chosen it. Every other USB device of the host stays closed |
| App ↔ its radio | Off by default. The radio's services take samples from a USB stick, so they count as untrusted: a user of their own each, no network, AppArmor profiles, a seccomp filter, no token. The app talks to them over one Unix socket and passes on what administrators ask ([the walls](sdr/SECURITY.md#6-inside-the-app)) |
| App ↔ radios on other machines | Closed by default, a port of its own (`8444/tcp`, option `radio_machines`). TLS 1.3, a certificate that each machine knows from the day it joined, a key for each machine, and an administrator's yes. The process at the port has no right in the app and cannot open a connection ([ADR-0061](architecture/decisions/0061-let-other-machines-into-the-app-through-a-gate.md)) |
| ESPHome node ↔ HA | Encrypted **native API** (per-node PSK) + authenticated OTA |
| Node internals (add-on ↔ stock host) | Add-on **holds its own keys**; does not inherit trust from host firmware |
| ESP-NOW mesh | **Out of the trust boundary.** Shared static PSK (a fixed key in the firmware, inferred) is assumed compromised; never used to authenticate anything that matters |

## 3. Controls (implemented in this repo)

- **No anonymous MQTT, no plaintext 1883 exposed** — the reference broker,
  `homeassistant/mosquitto/mosquitto.conf`, for the `tls` profile.
- **One switch between the tiers, and no silent one** — `mqtt_connection`
  (`ask`, `homeassistant`, `tls`) is the only setting that selects how the
  broker is reached. The default is `ask`, which connects to nothing; an
  install that already has its CA certificate keeps verified TLS. Nothing
  can turn verification off. Encryption can be turned off only by the hidden
  `mqtt_plain_text` opt-in, for a broker on this host or the local network.
- **Plain text is derived, never configured** — in the `homeassistant` profile
  the address, port and transport come from the Supervisor's service entry,
  re-read before every attempt; `mqtt_host` and `mqtt_port` are ignored. The
  entry must name an allow-listed provider (`core_mosquitto`, or the one in
  `mqtt_service_provider`), every address the name resolves to must be inside
  the host's internal network, and the bridge connects to the address it
  checked. Otherwise no socket is opened and no credential is sent
  (`bridge/biscuit_bridge/preflight.py`, `supervisor.py`).
- **Plain MQTT by opt-in stays off the internet** — `mqtt_plain_text` (the
  standalone bridge's `tls = false`) is accepted only when every address the
  broker's name resolves to is on this host or a local network, checked again
  and pinned before every attempt; otherwise `MQTT-09` and nothing is sent.
  Together with `homeassistant` it is `MQTT-12`, not a silent choice.
- **The service password stays in memory** — never written to `/data`, never
  put in the environment, never logged.
- **Who asked for what is on record** — every command that is more than listening
  leaves a line in the [audit log](audit-log.md) before it is sent and one with what
  came of it, and a refusal one, with the way in and, where it is known, the user's
  id. A scan that is repeated is counted. An attack that cannot be put on record is
  not sent, and nothing else waits for the disk (`bridge/biscuit_bridge/audit.py`).
- **What a command may do decides who may send it** — every catalogue command
  has a class: passive, active, managing or attack. The passive ones that capture
  nothing, and every stop, are for everyone. The rest needs an administrator: the
  app's page, or the integration's action, which looks up who called it. The
  class is in the shared core, and an entry without one does not load
  ([ADR-0036](architecture/decisions/0036-decide-by-class-who-may-use-a-command.md)).
- **Over MQTT, on any profile, only what is for everyone is accepted** — the
  bridge cannot check what a broker lets other clients publish, and on the
  Mosquitto app anything that can log in can publish to the node's command
  topic, on its TLS listener as on its plain one: the app answers every login
  as a superuser, so an access list added through its `customize` option is
  never consulted (measured on the app's own image, smoke test section 7). A
  confirmation token in a command therefore proves nothing about its sender.
  Everything else is refused and audited (`attack_not_accepted_over_mqtt`,
  `not_accepted_over_mqtt`) and stays available from the app's own interface,
  which ingress authenticates (`bridge/biscuit_bridge/runner.py`).
- **The tier is visible** — a warning in the log at every start, the Overview
  page, the retained topic `biscuit/<node>/connection` and a diagnostic
  entity and the support diagnostics say `tls-mutual`, `tls`, `local` or
  `plain`.
- **Least-privilege ACLs** — `homeassistant/mosquitto/acl.conf`; a node can only
  write its own subtree and read only its own `cmd` topic.
- **Per-node certificates** — generation steps in the Mosquitto README; one CN
  per node, rotate and revoke.
- **The same controls on EMQX** — `homeassistant/emqx/README.md` and its
  `acl.conf`. EMQX accepts anonymous clients and allows every topic until it is
  configured, and checks access when a client subscribes rather than on each
  delivery, so confining readers needs its deny-by-default rule set. Its plain
  listener on 1883 stays open to the network unless the operator rebinds it;
  the nodes never use it.
- **No connection without verification** — with TLS on, the bridge builds one
  verifying TLS context (chain and host name, TLS 1.2 or later) and has no
  setting that produces any other. A CA certificate that is missing or
  unusable, half a client-certificate pair, or `tls_insecure` leaves the
  bridge running with no broker connection at all: no socket is opened and no
  credential is sent, and the reason is reported as a coded set-up finding in
  the log and the interface (`bridge/biscuit_bridge/preflight.py`).
- **Command allow-list** — the bridge emits only the `CMD:` commands of its
  catalogue, each with the arguments it declares, checked one by one; anything
  else is refused and never becomes a frame
  (`bridge/biscuit_bridge/commands.py`, `catalogue.py`). The catalogue includes
  attack commands, behind three interlocks (terms accepted, master switch, a
  confirmation for each) and refused over MQTT, and commands that transmit
  without being attacks, which the interlocks do not cover
  ([what the commands can do](command-catalogue.md#what-the-commands-can-do)).
  What enforces the interlocks, the app's bridge or the integration, has every
  attempt that reaches it in its audit log, also one that was refused or found no
  Biscuit. An attempt from the app that does not get as far as the integration is
  in the app's log, with the reason: a request in a form that is not taken, no
  answer from Home Assistant, an integration that does not go together with the
  app, or Biscuit Recon from before the two PMKID commands that send
  deauthentication frames were attacks, to which they are not sent.
- **BLE control constraints** — the Biscuit's GATT link is unauthenticated/
  unencrypted until bonded, and only one central may connect at a time. Treat
  BLE as a local, physical-proximity control plane: site the node where only
  trusted parties are in BLE range, don't expose its control over the air, and
  keep the authenticated trust boundary at the MQTT/TLS broker between the node
  host and HA.
- **Untrusted input handling** — advertised device names are treated as hostile:
  the parser never raises, bounds memory on a desynced stream, and names are
  slugified before use in any topic/id (`parser.py`, `mqtt_publisher.slugify`).
- **What a scan hears stays in memory** — the app's Live results list is held
  where the Biscuit is connected, at most 500 devices, 100 detections, 100 devices
  that a search reported and 50 entries of disconnect frames, each until half an
  hour after it was last heard. It is never written, published or logged, and only
  administrators can read it. Bluetooth devices and Wi-Fi clients appear as
  `mac_mode` says. A flood of made-up devices replaces entries and cannot grow the
  list, and names are reduced to short printable text at the source
  (`bridge/biscuit_bridge/heard.py`, ADR-0028).
- **One place decides what may leave of what a scan hears**
  (`bridge/biscuit_bridge/sighting.py`): see the
  [table below](#what-leaves-of-what-a-scan-hears).
- **The app is confined by the kernel** — `addon/apparmor.txt`. No process may
  write to a program, a library or the integration's files in the image; write
  anywhere but the app's data and temporary folders; use a raw socket; mount;
  speak to anything but Bluetooth on the host's system bus, where that bus
  enforces it; or touch Home Assistant's configuration. The one exception to the last is
  `install-integration`, a program without options, which the app's processes can
  start but not change. The image is started under this profile on every pull
  request, tried against the folder, and nothing it does there may be refused
  (`scripts/addon_smoke.sh`, section 5; ADR-0034). That container has no system
  bus: the rules for Bluetooth were tried by hand, against a real bus with a
  stand-in for BlueZ.
- **The upload receiver is confined by itself** — it is the part that reads files
  from the network. It gets no environment but a home and the time zone, so not
  the Supervisor's token, and runs in a profile of its own: its settings, its
  archive, `/ssl` for its certificate, and internet sockets, UDP among them to look
  up the host of a lookup list. It can open neither the app's options, nor the key
  for hashed addresses, nor another process's environment, nor any other kind of
  network socket, and can start no other program (`addon/start_receiver.py`). The
  files and a netlink socket are tried in `scripts/addon_smoke.sh`, section 4, and
  `bridge/tests/test_addon_apparmor.py` holds the profile to its rules one by one.
  Before its port opens the receiver gives up every socket but those to the network,
  for as long as it runs (`receiver/wardrive_receiver/service/confine.py`): from then
  on it can connect to no other program on the host through a Unix socket, the host's
  system bus included. The kernel holds it to that without AppArmor, too. But AppArmor
  is what keeps it from the files and the processes of the app's other parts, which
  have such connections. What the receiver can still reach is in section 4.
- **The way to the Supervisor and to Home Assistant** — a Supervisor of November
  2026 or later puts a socket into the container of every app (`SUPERVISOR_SOCKET`).
  The app takes it where it is there: nothing secret is sent, and nothing crosses the
  network that every app on the host shares. Without it, or when it cannot be opened,
  the app goes over that network with the token that the Supervisor gave its container
  (`SUPERVISOR_TOKEN`), as before; the token is never sent over the socket. Both are
  open to whatever runs as the bridge, so neither holds back a bridge that is taken
  over; the upload receiver is given no token and can open no such socket (above).
  The Supervisor still puts the token into the container. Home Assistant is going to
  withdraw it, and has named no date for apps (looked up on 26 December 2026). Until the
  app has worked over the socket on real installations, its manifest leaves the settings
  that keep the network way (`supervisor_api_tcp`, `homeassistant_api_proxy`) at their
  default, which is on. An app that is given no way at all says so (`HOST-03`). The log
  and the support diagnostics say which way was used
  (`bridge/biscuit_bridge/supervisor.py`).
- **The integration is installed whole or not at all** — compared by SHA-256,
  written elsewhere and checked, and moved into the place of the old one. A start
  that is cut short in between is finished or undone by the next. A copy that
  somebody else installed is never changed, and what somebody changed in the app's
  copy is kept and reported. The installer follows no link in
  the folder it shares with the app's other processes.
- **Detections and probe requests stay there too** — they are not published over
  MQTT and reach no entity, so Home Assistant's recorder does not keep them. The
  networks a device asks for say where its owner has been: at most three names
  are kept for each device, each for half an hour after it was last asked for. The
  device a disconnect frame was addressed to is not kept, only whether it was meant
  for everybody. This does not hold for what a Biscuit reports as an ordinary
  Bluetooth device: AirTags, SmartTags, Flipper Zeros, card skimmers, Axon cameras,
  Meshtastic radios, other Find My trackers and iBeacons. Their name, pseudonym,
  signal and type, as the Biscuit gives them, are published like any Bluetooth
  device's, whatever scan is running. The identifier an iBeacon announces is not.
  Which scan reported a device is not part of what is published about it, but the
  scan that runs is published as the scan state, and tells the same to somebody who
  reads both (ADR-0035).
- **What a Biscuit says went wrong is not repeated** — its error text can name a
  network or a device. It is shown to administrators in the app, with an address in
  it replaced, and nowhere else: entities, MQTT and logs have a fixed code
  (`biscuit_refused`, `biscuit_error`).
- **Scans that take turns cannot attack** — the picker sends topics, never a
  command, and no topic leads to an attack, a handshake recorder or a scan that
  joins a network (`bridge/biscuit_bridge/scans.py`). Each scan passes the same
  checks and the same audit as any other command. Stop ends the turns, in the app or
  in Home Assistant, also when it cannot be delivered at that moment, and so does any
  other command that is not refused.
  Nothing about them is stored, and after a restart of the app or of Home Assistant
  no scan starts by itself (`scan_rota.py`, ADR-0035).
- **Raw device lines are never shown, stored or exported** — the capture tool
  (`capture_enabled`, off by default) holds a bounded window in memory, for
  administrators only. An allow-list redaction replaces everything the protocol
  does not define before a line reaches the interface, and there is no way to
  reveal the original (`bridge/biscuit_bridge/capture/`, ADR-0027). The option
  gates the app, not the integration's `the_cookie_jar/capture/*` commands: those
  give raw lines to any Home Assistant administrator, and every window and its
  first read are in the audit log.
- **Runtime** — the standalone bridge runs without root: its container as uid
  10001, its systemd unit with `ProtectSystem=strict`, dropped capabilities and a
  device allow-list. **The app runs as root inside its container**, as Home
  Assistant apps do: the Supervisor owns `/data`, and the init system starts as
  root. What limits it is the AppArmor profile above and its manifest: no
  privileged mode, no full access, no Supervisor API role, and two folders mapped:
  `/ssl`, read-only, and Home Assistant's configuration, which the profile closes
  to everything but the installer. It does hold two wide permissions: the host's
  D-Bus, for Bluetooth, and Home Assistant's API
  ([ADR-0016](architecture/decisions/0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)).
  Section 4 says what remains.
- **Other boards only listen** — each is sent the commands that its adapter knows, and
  none of them is an attack. A board is sent nothing but a question until it has said who it
  is. It takes four commands at once and then one a second, a stop excepted
  (`bridge/biscuit_bridge/platform/dispatcher.py`).
- **Authenticated, encrypted OTA** for ESPHome nodes (native OTA with the API's key),
  unlike the stock firmware's unsigned OTA.

### What leaves of what a scan hears

The live list, MQTT and the entities take a record that `sighting.py` has made, and
nothing else ([ADR-0028](architecture/decisions/0028-list-what-a-biscuit-hears-in-the-app.md)).
It

- leaves out what is weaker than `min_rssi`, whatever it is;
- leaves out people's devices with a randomised address when `drop_randomised` is on;
- calls a device what `mac_mode` makes of its address, and takes an address out of
  the name that the device gives itself, unless the mode is `raw`: a whole one, and
  the last two octets or more of its own, which many devices are called after;
- has no field that is not listed there. The same goes for what a Biscuit reports of
  its own state.

An administrator can have it kept, for one device at a time (**Upload nodes**). What is kept
is what is shown, less what the column says, and stays on this machine until it is deleted by
age ([ADR-0093](architecture/decisions/0093-what-the-apps-own-devices-hear-can-be-kept.md)).

A test works this table out from the code. The columns `raw`, `hashed` and
`truncated` say what stands for the device in each mode.

| What a Biscuit hears | `raw` | `hashed` | `truncated` | Live results | MQTT | Entity | Can be kept |
|---|---|---|---|---|---|---|---|
| A Bluetooth device | its address | a pseudonym | the vendor's part | yes | yes | yes | yes |
| A tracker | its address | a pseudonym | the vendor's part | yes | yes | yes | yes |
| An iBeacon | its address | a pseudonym | the vendor's part | yes | yes | yes | yes |
| A Wi-Fi client on a network | its address | a pseudonym | the vendor's part | yes | yes | no | no |
| A Wi-Fi client asking for a network | its address | a pseudonym | the vendor's part | yes | no | no | no |
| An access point | its address | its address | its address | yes | yes | yes | yes |
| One of an access point's beacons | its address | its address | its address | yes | no | yes | yes |
| A network telling a device to leave | its address | its address | its address | yes | no | no | yes |
| A device leaving a network | its address | a pseudonym | the vendor's part | yes | no | no | no |
| A Pineapple, which is an access point | its address | its address | its address | yes | no | no | yes |
| A Pwnagotchi | its address | a pseudonym | the vendor's part | yes | no | no | yes |
| A Flock camera | its address | a pseudonym | the vendor's part | yes | no | no | yes |
| Meta glasses | its address | a pseudonym | the vendor's part | yes | no | no | yes |
| A nyanBOX badge | its address | a pseudonym | the vendor's part | yes | no | no | yes |
| Another Biscuit | its address | a pseudonym | the vendor's part | yes | no | no | yes |

An access point is shown by its address in every mode, and so is the network that a
client was heard with. A name is what the device announces: it can still say whose it
is. The app's own log says that a line could not be read, and never what was in it.

Another board's reports go through the same record, so a phone that a GhostESP board heard is
treated like one that a Biscuit heard. Only such boards hear Zigbee and Thread devices. Those are
in the live results alone, under their address, a pseudonym or its first part, as the mode
says. An address that a network gave its device has no vendor's part, so `truncated` shows
the network only.

**Entity** means the attributes of the integration's two "last" sensors: the last one
heard, until the next. Those sensors are off by default, and Home Assistant's recorder
leaves these attributes out. Their state is a time, and so is that of the two sensors
that the app announces over MQTT, which have no such attributes. So nothing in this
table gets into Home Assistant's history (`tests/ha_integration/test_history.py`).

## 4. Residual risks & mitigations

| Risk | Mitigation / note |
|---|---|
| Stock host firmware is unsigned/unencrypted | Keep add-on secrets on the add-on, not host NVS; don't trust host-reported state for security decisions |
| ESP-NOW mesh join/spoof via shared PSK | Don't rely on the mesh; if mesh participation is ever needed, treat all mesh data as unauthenticated |
| Lost/stolen field node exposes its cert | Per-node certs + revocation; scope each node's ACL so one node's compromise can't read the fleet |
| MAC hash brute-force (≈2^48 space) | Keyed hash with a secret per-deployment key; rotate to break linkability; prefer `truncated` where counting suffices |
| Without AppArmor enforcement, whoever takes over a process of the app can read Home Assistant's passwords and tokens, and write to its configuration | Home Assistant OS enforces it. Elsewhere the app says so: in its log, on its Overview page (`HOST-01`) and in Home Assistant's notifications. It does not refuse to run. The option `integration: leave` does not take the folder away, so on such a system run the app only if you accept this |
| Whoever takes over the upload receiver can read every file in `/ssl`, the keys of the bridge and of other apps included, and can connect to other hosts | The names of its two files are options, and a profile cannot tell them from the others, nor listening from connecting. The receiver is off until you switch it on. Keep in `/ssl` only what is in use |
| Where the host's system bus does not enforce AppArmor, whoever takes over the app's bridge or interface may ask other services of the host for what the host allows its root user | Home Assistant OS does not: its bus is built without AppArmor. The access is as old as the app's own Bluetooth. The upload receiver cannot connect to the bus itself (section 3). Running the app's programs without root is on the [roadmap](ROADMAP.md) |
| A file in Home Assistant's configuration can be seen to exist, with its size and date, and its date can be changed | AppArmor does not mediate that. Its contents, name, permissions and owner are closed |
| Whoever takes over the app can use Home Assistant's API as an administrator | True since the app reaches proxied Biscuits (ADR-0016), and not changed by the profile. The interface accepts only the ingress gateway, radio input is parsed defensively, and the profile keeps a foothold from changing the app |
| The integration runs with Home Assistant's rights, so a compromised release would too | As with any integration. The image is signed and attested; [image publishing](security/image-publishing.md) says how to verify it |
| Whoever is within Bluetooth range of a board with an open console can send it any command, its attacks included | The firmware is made that way, and this app cannot change it. Use a cable for a board that stays in place, and switch its Bluetooth console off |
| Whoever takes over a service of the radio shares a kernel and a container with the app's credentials | True for every app on the host as far as the kernel goes. Inside the container four walls stand between them, each without the others ([ADR-0060](architecture/decisions/0060-put-the-radio-into-the-app-with-one-usb-stick.md)). On a system that does not enforce AppArmor (`HOST-01`) users, seccomp and the empty environment are left. The radio is off until somebody chooses a stick |
| Observation data at rest | None in Home Assistant's history since 1.0.0-alpha.10 ([what it has from before](legal-compliance.md#history-from-before-100-alpha10)); the receiver's archive has its own retention; consider disk encryption on the HAOS host |

### The `homeassistant` connection profile

These apply only to an install whose operator chose `homeassistant`. Review
trigger for all four: re-assess when the Mosquitto app offers TLS on the
host's internal network, and at each minor release of this project.

| Risk | Why it exists | What limits it |
|---|---|---|
| Traffic between the app and the broker can be read and altered by another app on the host that can spoof ARP | Plain MQTT on the network every app shares | Installations created on a current Supervisor drop `NET_RAW` for apps; Home Assistant Core's own broker connection has the same exposure; this app's connection cannot leave the host |
| The app holds an account that can read and write every topic on the broker | The Supervisor's service account is shared by all apps and unrestricted. A login of the app's own (`mqtt_password`) is no narrower: the Mosquitto app treats every login as a superuser and does not apply an access list | A login of its own still separates the app's credential from the one every app receives, so it can be changed or withdrawn on its own; the bridge parses radio input defensively; the app's AppArmor profile |
| Any broker client can read observations and send this node commands, including a device on the local network holding any Home Assistant user's credentials | The Mosquitto app applies no access list (every login is a superuser), and publishes its plain listener on the host | The addresses of Bluetooth devices and Wi-Fi clients are hashed by default, those of access points are not; only commands that listen and capture nothing, and stops, are accepted over MQTT on every profile; the plain ports can be taken off the local network in the Mosquitto app's Network settings (other apps on the host are unaffected). Those are still accepted from any client, and so are the ones that choose which Biscuit the app is connected to |
| Another app registers itself as the MQTT service | The first registration wins | Provider allow-list and the internal-address check |

### Plain MQTT to the operator's own broker (`mqtt_plain_text`)

Only for an install whose operator switched it on. Same review trigger as
above.

| Risk | Why it exists | What limits it |
|---|---|---|
| The broker password, every observation and every command can be read by anything on the local network | No TLS, by the operator's choice | Off unless set, hidden, and warned of at every start and wherever the tier is shown; confined to this host and local networks (never an internet address); in observations, the addresses of Bluetooth devices and Wi-Fi clients are hashed by default, those of access points are not |
| Anything on the local network can alter traffic, impersonate the broker, or start and stop the scans that only listen | No broker authentication without TLS | Nothing that transmits, captures, manages the Biscuit or attacks is accepted over MQTT; the address check stops the name being pointed off the network, though not at another device on it |
| A broker name that later resolves somewhere else | DNS is not authenticated | Resolved and checked before every attempt, and the bridge connects to the checked address only |

Not possible on the Mosquitto app as shipped: holding a login to its own
topics. The app applies no access
list (measured in the smoke test, section 7), so this record assumes every
login on that broker can read and write every topic.

## 5. Hardening checklist (deployment)

- [ ] `mqtt_connection` chosen deliberately: `tls` wherever the broker is on
      another machine or the host runs apps you do not fully trust.
- [ ] If `homeassistant`: the residual risks in section 4 accepted, and the
      app given its own broker login where the broker has an ACL.
- [ ] Private CA generated; `ca.key` kept offline.
- [ ] Per-node client certs issued; mutual TLS enabled (`require_certificate true`).
- [ ] ACL file applied and tested (node-01 cannot touch node-02's topics).
- [ ] `MQTT_PASSWORD` and `MAC_HASH_KEY` supplied via env/secret, not in the repo.
- [ ] ESPHome `api` encryption key and `ota` password set per node in `secrets.yaml`.
- [ ] `recorder.purge_keep_days` set to your lawful retention period.
- [ ] The app's Overview page does not show `HOST-01`: the system enforces the
      app's AppArmor profile.
- [ ] HAOS host on a trusted network segment / VLAN; broker not exposed to WAN.
- [ ] Node sited so only trusted parties are within BLE range of its control plane.
