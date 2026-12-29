# The Cookie Jar — Home Assistant app (add-on)

The app is the one thing to install. It has the interface for seeing, scanning
with and managing Biscuits, connects to those in range of the host's own
Bluetooth, publishes to MQTT if you want that, and can accept wardrive uploads
from nodes over HTTPS. It also installs The Cookie Jar's integration into Home
Assistant and keeps it up to date: that part reaches Biscuits through Bluetooth
proxies and gives them devices, entities and actions.

Home Assistant renamed add-ons to *apps* in 2026; the two words mean the same
thing here.

## Install

The Supervisor pulls a pre-built image,
`ghcr.io/infamousrusty/the-cookie-jar-addon:<version>`, for `amd64` and
`aarch64`. Each release builds it, runs the tests inside it, scans it and
signs it; see [image publishing](../docs/security/image-publishing.md) for how
to verify one.

1. [Add this repository to your app store](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Finfamousrusty%2Fthe-cookie-jar).
   By hand: **Settings**, **App store**, **Repositories** in the three-dot menu,
   `https://github.com/infamousrusty/the-cookie-jar`.
2. Install **The Cookie Jar** from the new repository's section and start it. On
   Home Assistant 2026.3, switch on **Advanced mode** in your user profile first:
   its store does not list an experimental app otherwise.
3. Open it. Under **Devices** it says what is left to do: restart Home Assistant,
   which loads the integration, and add your Biscuit. See
   [The Home Assistant integration](#the-home-assistant-integration).

The first time it runs it adds itself to Home Assistant's sidebar, for
administrators, and it starts with the host from then on. Both are switches on
the app's page: **Show in sidebar** and **Start on boot**. The app sets the
first one once and never again, so what you choose there stays. An install from
before 1.0.0-alpha.8 gets the entry too, once, when it is updated.

The host needs outbound access to `github.com` and `ghcr.io`. Updates are
offered by the Supervisor. For a short while after a release the new version
is listed before its image has been pushed: an update that fails on the pull
works when retried.

### Release notes

What changed in each version is in the app's **Changelog** tab and in the
update dialog before you update, and in the app itself under **System → What's
new** after. All three show the repository's [CHANGELOG.md](../CHANGELOG.md):
`CHANGELOG.md` in this folder is a link to it, and the image carries a copy.
The update dialog shows the whole changelog, newest release first (see
[ADR-0017](../docs/architecture/decisions/0017-show-one-changelog-on-the-update-screens-and-in-the-app.md)).
This is an alpha series: read the notes before each update.

What the app does not do, or not yet, is on the page of
[known limitations](../docs/known-limitations.md). Something else is wrong?
[Say so](https://github.com/infamousrusty/the-cookie-jar/issues/new/choose).

### Build from source instead

Each release also carries a bundle whose manifest names no registry image, so
the Supervisor builds the image on the host.

1. Download `the-cookie-jar-addon-<version>.tar.gz` from the
   [release](https://github.com/infamousrusty/the-cookie-jar/releases) and check
   it against the release's `SHA256SUMS`.
2. Extract it into the host's local apps directory: the `local_apps` share
   over Samba or SSH (named `addons` on older installations). The archive's
   top-level folder is the slug, `the_cookie_jar`.
3. In **App store**, choose **Check for updates** from the three-dot menu and
   install **The Cookie Jar** from the local apps section.

The build downloads the pinned base image and the Python dependencies, so the
host needs outbound access to `ghcr.io` and `pypi.org`. The dependencies are
the exact versions in `requirements.txt` beside the Dockerfile, each file
checked against its SHA-256 before it is installed, so a build on your host
installs the same packages as the published image or stops. A local install and a
repository install are separate apps with separate `/data`; use one.

To build from a checkout, run `scripts/stage_addon.sh` (it copies the bridge
and receiver packages into `addon/rootfs/`, which the Dockerfile expects), copy
the `addon/` folder to the host as `the_cookie_jar/` and delete the `image:`
line from its `config.yaml`.

> **Renamed from `biscuit_bridge`.** The Supervisor keys an app's `/data` by its
> slug, so an existing `biscuit_bridge` install is a different app: uninstall
> it, install this one and re-enter the options. No release shipped the old
> slug, so only development installs are affected.

## What the host can have

Neither is needed for a Biscuit that Home Assistant reaches through a Bluetooth
proxy.

- A **Bluetooth adapter** (BLE), for the app's own Bluetooth. The app reaches
  BlueZ over the host D-Bus (`host_dbus: true`). A host without one (often a
  virtual machine) shows the `BLE-01` set-up finding and keeps running;
  Biscuits reached through ESPHome Bluetooth proxies still show under
  **Control, Devices** and can be driven from there as fully as from their
  device in Home Assistant: the app asks Home Assistant through its Core API
  (`homeassistant_api: true`), which routes each command through the
  integration's own gated path, so the attack interlocks and audit log apply
  unchanged (see
  [ADR-0016](../docs/architecture/decisions/0016-reach-proxied-biscuits-from-the-app-through-home-assistant.md)).
- An **MQTT broker**: the Mosquitto broker app on the same host, with no
  certificates to make, or any broker reached over verified TLS. Which one is
  the first thing the app asks; see the next section.

- An **RTL-SDR stick**, for the software radio. It is off by default; see
  [The radio](#the-radio).

## The Home Assistant integration

Home Assistant lets only an integration connect through its Bluetooth proxies, so
The Cookie Jar has a part that runs inside it. The app carries that part, of its
own release, and puts it into the `custom_components` folder of Home Assistant's
configuration. The option **Home Assistant integration** (`integration`) says what
it does at each start:

| Option | What happens |
| --- | --- |
| `install` (default) | The integration is installed, or updated when the app was. One that is already right is not touched |
| `leave` | Nothing. You install and update it yourself |
| `remove` | The copy the app installed is taken away |

- **Restarts.** Home Assistant loads integrations when it starts, so it needs a
  restart after the first installation and after each update of the app, whose
  version the integration shares. Until then the one that is loaded keeps working,
  and the app speaks to it. The app never restarts it by itself. It shows the button under
  **Devices**, and one notification in Home Assistant.
- **A copy from elsewhere** (the Marketplace, HACS, by hand) is never changed or
  removed. The app says so if its version differs. To hand it over to the app,
  delete the folder `custom_components/the_cookie_jar`, restart the app and then
  Home Assistant. Your Biscuits stay set up. (The Marketplace refuses to uninstall
  an integration while something is set up in it, so delete the folder by hand.
  From then on, leave its updates in the Marketplace alone: one would replace the
  app's copy with one of its own.)
- **The app's copy, changed by you**, is replaced with the app's own at the next
  start of the app. The changed copy is kept in `.the_cookie_jar` in the
  configuration folder, the last three of them, and the app says so under
  **Devices** and in a notification. Delete what you no longer need. To work on the
  integration, set the option to `leave` first.
- **Coming from Biscuit Recon**, the integration's name before 1.0.0-alpha.10: see
  the [quick start](../docs/quickstart.md#coming-from-biscuit-recon).
- **Uninstalling the app** does not remove the integration, because Home Assistant
  tells an app nothing about being uninstalled. Remove your Biscuits under
  **Settings → Devices & services → The Cookie Jar**, set the option to `remove`,
  restart the app, restart Home Assistant, and then uninstall the app.

### What the app can reach in Home Assistant's configuration

The Supervisor gives an app the whole configuration folder or none of it, and it
also holds `secrets.yaml` and Home Assistant's sign-in tokens. The app therefore
has an AppArmor profile ([`apparmor.txt`](apparmor.txt)), enforced by the host's
kernel:

- No process in the app can open, read or write a file in that folder, root
  included, except one small program,
  [`install_integration.py`](install_integration.py).
- That program runs once, at each start. It can reach the integration's own
  folder, a folder of the app's (`.the_cookie_jar`), and `custom_components` itself
  to put it in. It cannot read `secrets.yaml` or `.storage` either.
- No process in the app can change that program, what it installs or what it says
  came of it.
- Of the host's system bus, which the app has for the host's Bluetooth adapter,
  the profile allows Bluetooth and no other service.
- The radio, once you switch it on, has three profiles of its own. None of its programs
  reaches the app's options, keys or token, this folder, or a program other than itself. Only
  the one that opens the stick reaches USB, and only the one at the port for other machines
  the network.
- The upload receiver, once you switch it on, has rules of its own. Of the app's
  files it reaches its own settings and archive: not the options, not the key for
  hashed addresses and not the token for Home Assistant. Once it runs it can open no
  socket but to the network, so it reaches no other program on the host through a Unix
  socket, the system bus included.

What is left:

- On a system that does not enforce AppArmor, only the app's own code keeps its
  processes out of the folder, and they run as root. The app then says so, on its
  Overview page and in Home Assistant's notifications (`HOST-01`). Running it
  there is not recommended. Home Assistant OS enforces it.
- The rule for the system bus is enforced by that bus and not by the kernel, and the
  bus of Home Assistant OS is built without it. There, whoever takes over the app can
  ask other services of the host for what the host allows its root user. The upload
  receiver cannot: it has given up the sockets that reach the bus.
- The upload receiver can read all of `/ssl`, where its certificate is, and so the
  keys of the bridge and of other apps in there. It can also connect to other
  hosts.
- That a file in the folder exists, its size and its date can be seen. Its
  contents cannot.
- The integration runs inside Home Assistant with Home Assistant's rights, as
  every custom integration does. The image it comes in is signed, and
  [image publishing](../docs/security/image-publishing.md) says how to check that.

[ADR-0034](../docs/architecture/decisions/0034-one-product-the-app-installs-its-integration.md)
has the reasons.

### If the integration could not be installed

The app runs all the same. The reason is under **Devices** and in the Log tab, on
a line that begins `integration:`. The app tries again each time it is started.

| Reason | What to do |
| --- | --- |
| `no_access` | The folder is missing or read-only for the app. Check that Home Assistant's configuration can be written to, and that the log of the host names no refusal for `the_cookie_jar` |
| `no_space` | Make room on Home Assistant's disk |
| `unusual_folder` | `custom_components`, or the app's `.the_cookie_jar` beside it, is a link, which the app does not follow. Install the integration by hand and set the option to `leave` |
| `not_an_integration` | There is a file or folder `custom_components/the_cookie_jar` that Home Assistant could not load either, for example a copy that was cut short. The app leaves it alone. Delete it and restart the app |
| `incomplete` | The app's image is damaged. Install the app again |
| `write_failed` | The log line above it has the cause |

## Connecting to the MQTT broker

The app does not connect to a broker until `mqtt_connection` says how. A new
install has `ask`: it starts, opens its interface and shows a **Set-up
needed** card with the two choices. Set the option on the **Configuration**
tab and restart the app.

| | `homeassistant` | `tls` |
| --- | --- | --- |
| For | The Mosquitto broker app on this host, as installed | A broker with a certificate, on this host or another |
| What you set up | Nothing | The CA certificate in `/ssl`, a broker account for the node; optionally a client certificate |
| Where the broker's address comes from | The Supervisor, which the broker app registers with. `mqtt_host` and `mqtt_port` are ignored | `mqtt_host` and `mqtt_port` |
| Transport | Plain MQTT that stays inside the host (TLS with verification if the broker announces it) | TLS 1.2 or later; the broker's certificate and name are always verified |
| Account | The Supervisor's service account, shared by every app on the host. Set `mqtt_password` to use the node's own (`mqtt_username`) | The node's own |
| Shown as | `local` | `tls`, or `tls-mutual` with a client certificate |

**What `homeassistant` does not give you.** It is the mechanism Home Assistant
documents for apps and the one most of them use, and it needs no certificates.
It is not encrypted: another app on the same host that can interfere with the
host's internal network could read or alter the traffic, and with the service
account this app can read and write every topic on the broker, as every other
client of a stock broker can. The `tls` profile has neither weakness. The
[security notes](../docs/security.md) list the risks that remain and what
limits them. The app does what it can on its own side:

- The broker's address, port and transport are taken from the Supervisor on
  every connection attempt and cannot be typed in, so plain MQTT cannot be
  pointed at another machine.
- Only a broker registered by the official Mosquitto app (`core_mosquitto`) is
  accepted. For another broker app that registers with the Supervisor, name it
  in `mqtt_service_provider`.
- The app connects only to an address it has checked to be inside the host's
  internal network (`172.30.32.0/23`). Otherwise it sends nothing.
- The service password is held in memory only: it is not written to `/data`
  and not logged.
- Over MQTT the app accepts, on this profile and on `tls`, the commands that
  listen and capture nothing, and every stop. Attacks, and commands that
  transmit, capture handshakes or packets, or manage the Biscuit are refused,
  because anything that can log in to the broker could have sent them. A login
  of the app's own does not change that: the Mosquitto app treats every login
  as a superuser, and an access list added through its `customize` option is
  not applied. They remain available from the app's own interface, an attack
  with the same acceptance and confirmation as before
  ([who may use a command](https://github.com/infamousrusty/the-cookie-jar/blob/main/docs/command-catalogue.md)).
- To keep devices on your local network off the broker's plain port, clear
  the host ports for 1883 and 1884 in the Mosquitto app's **Network**
  settings. Apps on the host, Home Assistant included, reach the broker on
  the host's internal network and are not affected; devices elsewhere then
  need the TLS port.
- The connection's tier is in the log at every start, on the Overview page
  and in the **Broker connection** diagnostic entity in Home Assistant.

For `tls`, [`../homeassistant/mosquitto/`](../homeassistant/mosquitto/README.md)
has the broker's reference configuration, ACL and certificate steps, which are
what CI tests this app against. The EMQX app does not register with the
Supervisor, so `homeassistant` cannot find it: use `tls`, or plain MQTT below.
See [`../homeassistant/emqx/`](../homeassistant/emqx/README.md) (its name on
the host is `a0d7b954-emqx`, not `core-mosquitto`).

### Plain MQTT to your own broker (hidden option, not encrypted)

For a broker that has no certificate and does not register with the
Supervisor (EMQX, or a broker on another machine on your network), there is
one more route. It is hidden under **Show unused optional configuration
options** and off unless you set it:

1. Set `mqtt_connection` to `tls`.
2. Set `mqtt_host` and `mqtt_port` to the broker's plain listener (usually
   port 1883), and `mqtt_username` / `mqtt_password` to the node's account.
3. Switch on `mqtt_plain_text`, then restart the app.

What it accepts and what it costs:

- **Nothing is encrypted.** The broker password, every observation and every
  command cross the network in clear. Anything on that network can read
  them, and send the node scanning commands.
- The broker must be on this host or your local network: every address its
  name resolves to must be loopback, the host's internal network, a private
  IPv4 range (RFC 1918), link-local, or IPv6 unique-local or link-local. A
  broker on an address routed on the internet is refused with `MQTT-09` and
  nothing is sent. The check is made again before every connection attempt.
- Over MQTT only the commands that listen and capture nothing, and every stop,
  are accepted, as on every profile.
- The log says so at every start, the Overview page shows the tier (`local`
  for a broker on this host, `plain` for one elsewhere on the network) and so
  do the support diagnostics and the **Broker connection** entity.
- With `mqtt_connection` set to `homeassistant`, the switch is a conflict
  (`MQTT-12`) and nothing connects until one of them is changed.

Owner decision 4 in
[ADR-0014](../docs/architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md)
records why this exists and why the internet is excluded.

An install from before this option existed reads `ask` after the update. If
its CA certificate is in place it keeps its verified TLS connection, and the
log asks for `mqtt_connection` to be set to `tls` to make that explicit. No
update moves an install to plain MQTT.

## Options

| Option | Meaning |
| --- | --- |
| `node_id` / `name` | Node identity: topic root and Home Assistant device name |
| `mqtt_connection` | How to reach the broker: `ask` (default; nothing is connected until you choose), `homeassistant` or `tls`. See above |
| `mqtt_service_provider` | Optional, `homeassistant` only. The slug of the broker app to accept in place of the official Mosquitto app, as the `MQTT-11` finding names it |
| `mqtt_host` / `mqtt_port` | The broker's address, for `tls`. Ignored by `homeassistant` |
| `mqtt_plain_text` | Hidden, off unless set. Plain MQTT, not encrypted, to `mqtt_host`, on this host or the local network only. See "Plain MQTT to your own broker" |
| `mqtt_username` / `mqtt_password` | The node's broker account. Required for `tls`. With `homeassistant`, leave the password empty to use the Supervisor's service account. The password is masked in the UI |
| `mqtt_ca_cert` | For `tls`: the CA certificate that signed the broker's certificate. Default `/ssl/mqtt-ca.crt`. Until the file is there the app runs without a broker connection and says so (see below) |
| `mqtt_client_cert` / `mqtt_client_key` | Optional. This node's certificate and key under `/ssl`, for a broker that requires mutual TLS. Set both or neither; the key must not be passphrase-protected |
| `integration` | What the app does with its Home Assistant integration: `install` (default), `leave` or `remove`. See [The Home Assistant integration](#the-home-assistant-integration) |
| `mac_mode` | `raw` / `hashed` (default) / `truncated` data-minimisation mode for the addresses of Bluetooth devices and Wi-Fi clients. Access points always keep theirs |
| `mac_hash_key` | Optional. See below. Masked in the UI |
| `min_rssi` | RSSI floor (dBm). What was heard more weakly is neither shown, counted nor published |
| `drop_randomised` | Drop randomised (locally administered) MAC addresses. For a Biscuit on this app's own Bluetooth or cable; the integration has no such option |
| `ble_discover_interval` | Seconds between device re-scans |
| `ble_auto_reconnect` | On by default: go back to the Biscuit when its connection is lost, and after a restart. See [below](#when-the-connection-to-a-biscuit-is-lost) |
| `legal_region` | Terms variant for this node: `uk_eu`, `us` or `international` (default). A country code or locale is accepted |
| `attacks_enabled` | Master switch for offensive commands on this app's own Bluetooth. Off by default. **It has no effect yet**: the app cannot record the acceptance of the terms, so these commands stay refused (`terms_not_accepted`). For a Biscuit the integration reaches, the integration's own options apply |
| `capture_enabled` | Off by default. When on, an administrator can record up to 2 minutes of what a Biscuit sends, under **Capture** in the app, to share for decoder development. Names, addresses and positions are replaced before anything is shown; nothing is written to disk |
| `board_ports` | The USB ports of boards other than a Biscuit that are plugged into this machine. The app can use these and no other. Add the board under **Devices** afterwards. Empty by default. **Home Assistant does not start the app while a port on this list is missing**, so take a board off it before you unplug it for good. Boards reached over Bluetooth do not go here |
| `receiver_enabled` | Run the upload receiver. Off by default. See below |
| `receiver_certificate` | `auto` (default), `own` for a certificate that the app makes, or `ssl` for the two files in the next row. See [the upload receiver](#the-upload-receiver) |
| `receiver_tls_cert` / `receiver_tls_key` | Your own certificate (full chain) and key for the upload port, if you have one, under `/ssl`. Defaults `/ssl/fullchain.pem` and `/ssl/privkey.pem`, where the Let's Encrypt app writes them |
| `receiver_retention_days` | Uploads and what was indexed from them are deleted after this many days (1 to 365, default 14) |
| `receiver_remember_devices_days` | 0 by default: a device is forgotten with the last upload that heard it. With a higher number (up to 3650) the app remembers it for that many days after it was last heard, also when the uploads are deleted: its address, name and vendor, what it is taken for, and when, how often and how strongly it was heard, but never where. Not remembered beyond their uploads are Bluetooth addresses that are not known to be fixed, nameless Wi-Fi addresses that a device made up, and networks whose name asks to be left alone (`_nomap`, `_optout`). An upload that you delete yourself is forgotten at once |
| `receiver_trusted_proxies` | Addresses or CIDR ranges of reverse proxies in front of the upload port. Only their `X-Forwarded-For` is believed. Empty by default |
| `receiver_first_seen_events` | Off by default. When on, each upload's devices the receiver has not seen before become events of a "New device seen" entity in Home Assistant, at most 20 per upload. An event carries a pseudonymous device key (an HMAC under a key kept in the app's data), the radio, detection category, vendor, signal and time: never the address, network name, position or uploading node. A network whose name asks not to be mapped (`_nomap`, `_optout`) makes no event. **Home Assistant's recorder keeps these events for its own history period, outside the receiver's retention**: the receiver deleting an upload does not delete the events it caused |
| `receiver_home_assistant_details` | Off by default. When on, each sender of the receiver becomes a device in Home Assistant, with whether it is connected, when its last data came, its open findings, and how many trackers, cameras, networks and so on it heard within the last hour; and each new finding becomes an event of a "New finding" entity, with its rule and how it is rated. The names that you gave the senders are published; an address, a network name or a position never is. **Home Assistant's recorder keeps this for its own history period, outside the receiver's retention**. See [`../docs/mqtt-topics.md`](../docs/mqtt-topics.md#senders-and-new-findings-opt-in) |
| `radio_enabled` / `radio_stick` | The software radio, off by default, and the one USB device that the app may open for it. Choose the stick in the app under **Radio → Set up**, which sets both. If the app does not start because this device is missing, plug it in or clear `radio_stick`. See below |
| `radio_machines` | Off by default. Lets radios on other machines into the app, at the port `8444/tcp` under Network. Open and close it in the app under **Radio → Set up**, which sets the option and the port together |
| `radio_decoders` | On by default, and used only while the radio is on. The programs that make sense of what the radio picks up: weather sensors, aircraft, ships, amateur positions and LoRa. Each waits until you set it up in the app under **Radio → Decoders**. Switched off, they save about 130 MB of memory |
| `map_tile_url` | The map's tile server, as a template with `{z}`, `{x}` and `{y}`, and optionally `{r}` where the server's name for a tile of twice the detail has `@2x` (`{y}{r}.png`): the map asks for those on a high-density screen. Unset by default: the map draws its points on a plain grid and fetches nothing, because every tile request tells the tile server which area you are looking at. `https`, or `http` to a private or loopback IP address only. A template the app does not accept is not used, and the map says why |
| `map_tile_attribution` | The credit line the tile provider asks for, shown on the map |

### If the node does not appear in Home Assistant

A broker setting the app cannot use stops the broker connection, not the app.
The app starts, opens no connection and sends no password, and says what is
missing in three places: a **Set-up needed** card on the page that opens first
(**Open Web UI**, the Overview), the Log tab (a line beginning
`set-up needed`), and the `setup` list of the overview API. Each finding has a
code, what was checked, and the one action that resolves it. Do that, then
restart the app. Where a finding says it is checked again by itself (`MQTT-01`
and most of `MQTT-10`), no restart is needed: the app keeps looking and
connects when the cause is gone.

| Code | What was found | What to do |
| --- | --- | --- |
| `MQTT-01` | `mqtt_connection` is `homeassistant` and no app on the host has registered an MQTT broker with the Supervisor. The Mosquitto app withdraws its registration while it is stopped; the EMQX app never registers | Install and start the Mosquitto broker app. Checked again by itself. For EMQX or another broker, use `tls`, or plain MQTT (see above) |
| `MQTT-02` | `mqtt_connection` is `ask`. A new install is here | Set it to `homeassistant` or to `tls` (see "Connecting to the MQTT broker") |
| `MQTT-03` | `mqtt_ca_cert` is not set, or names a path that does not exist, is not a file or cannot be read. An install that has chosen `tls` is here until its certificate is in place | Put the CA certificate that signed the broker's certificate at that path, or set the option to where it is. The app reads certificates from Home Assistant's `/ssl` folder. [`../homeassistant/mosquitto/README.md`](../homeassistant/mosquitto/README.md) shows how to make one |
| `MQTT-04` | The file `mqtt_ca_cert` names is not a PEM CA certificate | Point the option at the PEM file of the CA certificate |
| `MQTT-05` | Only one of `mqtt_client_cert` and `mqtt_client_key` is set | Set both for a broker that asks for client certificates, or clear both |
| `MQTT-06` | `mqtt_client_cert` or `mqtt_client_key` names a path that does not exist, is not a file or cannot be read | Put the node's certificate and key in `/ssl`, or clear both options |
| `MQTT-07` | The certificate and key do not belong together, or the key has a passphrase | Supply the certificate with the key it was issued for, with no passphrase on the key |
| `MQTT-08` | `mqtt.tls_insecure` is set (standalone bridge only; the app has no such option) | Remove it. Verification of the broker's certificate cannot be turned off |
| `MQTT-09` | `mqtt_plain_text` is on (standalone: `mqtt.tls` is `false`) and `mqtt_host` resolves to an address that is not on this host or the local network, or does not resolve | Point `mqtt_host` at a broker on this host or the local network, or switch plain MQTT off and use TLS |
| `MQTT-10` | The broker's registration could not be read from the Supervisor: it refused, did not answer, or returned something unusable | Checked again by itself. If it stays, restart the app, or use `tls`. On the standalone bridge, which has no Supervisor, `homeassistant` cannot work: use `tls` |
| `MQTT-11` | The broker on this host was registered by an app other than the one accepted, and the finding names it | If that app is this host's broker, set `mqtt_service_provider` to the name shown. Otherwise use `tls` |
| `MQTT-12` | `mqtt_connection` is `homeassistant` and `mqtt_plain_text` is on: the announced broker and your own cannot both be used | For your own broker without TLS, set `mqtt_connection` to `tls`. For the announced one, switch `mqtt_plain_text` off |
| `BLE-01` | The host has no Bluetooth adapter, or Bluetooth (BlueZ) is not running or switched off. Discovery is retried less often, up to every 15 minutes, and logged again only if the cause changes | Give the host a working adapter (pass a USB adapter through to a virtual machine). A Biscuit reached through Bluetooth proxies needs no adapter: add it under **Devices**. Checked again by itself |
| `STO-04` | The upload receiver refuses uploads because there is no room for them: less than 2 GiB of the disk are free, which Home Assistant needs for its backups and updates, or the uploads and their index take all of the 8 GiB that they may. The finding says which. Nodes are asked to send again later, retention goes on, and what is stored can be looked at. If the app was started without a free byte on the disk, only retention goes on | For the disk, make room, for example by deleting old backups. For the 8 GiB, delete uploads on the **Uploads** page or set `receiver_retention_days` to fewer days. Checked again by itself; for the disk, the finding goes when about 256 MiB more than the 2 GiB are free |
| `STO-05` | The upload receiver found data that a newer release of the app wrote: its index, its upload nodes, its saved searches or its lookup lists. This happens when an older release is put back. The finding names the part and both versions. The receiver leaves that part as it is and refuses what would change it; with the index or the nodes that is every upload, and with the index no upload is deleted after its period either | Update the app to that release or a later one, or restore a backup of the app from before it, which also removes every upload received since that backup ([what still works meanwhile](../receiver/README.md#data-from-a-newer-release)) |
| `STO-06` | The index of the uploads is damaged, for example by a memory card that wears out or a power cut. Every upload is refused, and none can be looked at. The uploads themselves are kept apart from the index and are still there | Open the app's **Dashboard** page and choose **Make the index anew**. Reviews and notes are kept beside the uploads too and come back with them; those of an index that was damaged before 1.0.0-alpha.11 first ran are taken from it as far as they can be read. The audit trail is only in the index and is taken over as far as it can be read; the page says how much was not. If this comes back, replace the disk or card ([details](../receiver/README.md#making-the-index-anew)) |
| `HOST-01` | This system does not hold the app to its AppArmor profile. Everything works, and nothing but the app's own code keeps it away from Home Assistant's passwords and sign-in tokens (see "What the app can reach in Home Assistant's configuration") | Run the app on Home Assistant OS, or on a system that has AppArmor switched on |
| `HOST-02` | Home Assistant's Supervisor does not say whether the person who opened the page is an administrator, or could not be asked for its version. Everything but the Overview and What's new is for administrators, so it stays closed. The app goes on working | Update the Supervisor to 2026.10.4 or later, then load the page again |
| `HOST-03` | Home Assistant's Supervisor gave the app no way to reach it. Biscuits in Home Assistant, the broker on this host and every page for administrators need that | Update the app. If there is no update, report it with the version of your Supervisor (**Settings → About**) |
| `APP-01` | A fault in the app ended a part of it, which the finding names, and the app started that part again | Nothing, if it goes away by itself within 15 minutes. If it stays or comes back, restart the app and report it with the log, which has the cause |

The part that carries out commands is started again once. If it ends a second
time within 15 minutes the app stops, with a last line in the log that says so:
running on, it would look ready and carry out no command, a Stop included.
Home Assistant starts it again by itself only where **Watchdog** is switched on,
on the app's page.

`MQTT-03` to `MQTT-07` concern the certificate settings, so they arise once
`tls` is chosen. The standalone bridge reports the same findings with its own
setting names (`mqtt.ca_cert` for `mqtt_ca_cert`).

With no finding, a broker that cannot be reached or that refuses the node is a
different matter: the app keeps trying and logs the cause
([connection behaviour](../docs/mqtt-topics.md#connection-behaviour)).

### When the connection to a Biscuit is lost

This is about a Biscuit on the app's own Bluetooth. The app says that the link is
gone and connects again: after a second, then less and less often, and at least
once a minute, until the Biscuit is back. It also goes back to it after a
restart of the app.

- A scan that was running is **not** started again, and neither is an attack.
  Start it again yourself. The Biscuit may still be at it: a Stop works as soon
  as the link is back.
- A Biscuit takes one connection at a time, so its phone app cannot connect
  while this app holds the link. Under **Devices**, choose **Release for 10
  minutes**, or **Disconnect** to let go of it for good.
- **Disconnect** stops a scan or an attack that you started from here before it lets
  go, and so does the end of the app. When the Biscuit does not confirm that within a
  second, the page and the log say that it may still be running. **Release** leaves it
  running.
- **Disconnect** is remembered over a restart. A connection is restored only to
  the Biscuit that you connected to yourself.
- Switch `ble_auto_reconnect` off to have none of this: a lost link then stays
  lost until you connect again.

An automation can follow the **Biscuit link** entity: `connected`,
`reconnecting`, `pending` (released, and not back yet) or `disconnected`.

### If the app stops straight after starting

A setting the app cannot run with at all stops it, and the Log tab says
which on one line. A line that begins `run.sh: error:` names an option of the
wrong type or a missing options file. A line with `configuration error:` comes
from the bridge and names its own setting, for example a `node_id` with a character that
it cannot have. Correct the option and start the app again. A line that
says that a part the app cannot do without ended again is a fault in the app and
not a setting: see `APP-01` above.

### The upload receiver

Nodes that record a wardrive and upload it afterwards send it here, each with
its own bearer token. The receiver is a separate program from the bridge, with
its own listener: it is not part of the web UI and does not go through ingress.
[`../receiver/README.md`](../receiver/README.md) describes what it checks and
stores.

It is off until you do two things, both under **Upload nodes** in the app's interface:

1. **Switch it on** there. That sets `receiver_enabled`, gives port `8443/tcp` a port of
   the host, and starts the app again. The same two settings are on the app's
   Configuration page in Home Assistant.
2. **Register each node.** The page shows the token, once, with the address to send to and
   what the node needs to check the certificate. A lost token is replaced by rotating it
   there.

**You need no certificate, and Home Assistant itself may be without HTTPS.** The receiver
serves HTTPS only, and makes a certificate of its own for that. It is on no public list, so a
node has to be told which one it is: the page has it as a file and as a fingerprint. If you
have a certificate for the host's name, put it under `/ssl`: `receiver_certificate` set to
`auto` takes it if both files are there at the first start of the receiver. After that it stays
with the one it began with, because the nodes know that one. `own` and `ssl` choose by hand.
The app's own certificate is in the app's data, so it is in your backups and comes back with them.

**For a program that cannot be told to trust that certificate** there is **Add a file** under
**Uploads**: save the drive there, and choose the file in the browser. That needs no port, no
token and no certificate, only a receiver that is on.

If the receiver does not run, **Upload nodes** says why.

A node then uploads to
`https://<host>:<port>/api/biscuit_wardrive/v1/ingest` with
`Authorization: Bearer <token>`.

Once it is on, Home Assistant gains a second device, "<node name> upload
receiver", with the receiver's counters: uploads and observations held, nodes
registered, the size of the archive, how much of the storage limit is used, and whether it
is running.
How many findings are open is among them. They are counts only: no node name, token,
address or position is published, unless you switch on
`receiver_home_assistant_details`, which adds the senders by name.
One of them, **Retention problem**, turns on if a retention run could not
delete something that was due; build an alert on it. Let the alert cover
"unavailable" too: the entities are unavailable while the receiver has no index to count
in (`STO-05`, `STO-06`, and `STO-04` if the app was started on a full disk), and while `STO-05` names the index nothing is deleted. Switching
the receiver off again removes the device's entities.
[`../docs/mqtt-topics.md`](../docs/mqtt-topics.md) lists them.

The receiver runs under the app's supervisor beside the bridge. If it crashes
it is restarted; if it crashes five times in a minute it is left stopped and
the log says so, and the bridge keeps running either way. A change to its
options takes effect when the app restarts. Its archive, index and node
credentials (stored as digests) are in `/data/receiver`, so they are part of
Home Assistant backups.

**What your own devices hear** can be kept as well: this app's Biscuit, those in Home
Assistant, the boards and the decoders of the radio. Each has a switch under **Upload nodes**,
and all are off. It lies in the same archive and is deleted at the same age. Wi-Fi clients,
key fobs and tyre sensors are never kept.

**While a backup copies the app's files, uploads are refused** (`503 backup_running`), so that
what is in the backup belongs together. Nodes send again a minute later. That takes as long as
copying the files does. After a restore, the uploads received since the backup are gone, and
so are the tokens of nodes that were added since.

**The archive and its index may take 8 GiB together**, and 2 GiB of the disk are always left
free. The index is by far the larger part, about twelve times the size of the uploads, so
8 GiB are enough for some 600 MiB of them. If that is not enough, set
`receiver_retention_days` to fewer days or delete uploads by hand.

For a bug report, **Download support diagnostics** on the same page gives a
small JSON file with the receiver's settings, versions, counts and sizes. It
holds nothing from an upload and names no node, token, address or path, so it
can be attached to a public issue; read it first all the same. Each download
is recorded in the receiver's audit trail.

Exposing the port to the internet is your decision. The receiver authenticates
every upload, locks out an address after repeated failures and limits sizes and
rates, but it has no limit on the number of simultaneous connections: for an
internet-facing port, put a reverse proxy in front and list it in
`receiver_trusted_proxies`.

### The radio

With an RTL-SDR stick in the machine that runs Home Assistant, the app shows the spectrum
and a waterfall, scans, and plays FM radio. It only receives. Choose the stick under
**Radio → Set up** in the app; everything else is described in
[the radio in the app](../docs/sdr/IN_THE_APP.md). No real stick has been tried yet.

- The app may open that one USB device and no other. It has no `usb` in its manifest.
- A small computer near the antenna can
  [bring its radios](../docs/sdr/IN_THE_APP.md#3-radios-on-other-machines) into the app. The
  port for that is closed until you open it. Nobody gets in without a text that works
  once, and your yes.
- The radio is six programs beside the bridge. Each has a user of its own, no
  token, and a security profile that keeps it away from the app's files and from Home
  Assistant's. The one with that port runs only while it is open, and the others have no network.
- If the stick is missing when the app is started, Home Assistant does not start the app.
  The app therefore takes a missing stick out of the option when it stops.
- Its settings are in `/data/radio` and in backups, and so is the key of its certificate for
  other machines (`/data/radio-gate`). What scans have heard is left out.

### Secrets and state

- The Supervisor stores options, including the two masked ones, in
  `/data/options.json`, which only this app can read. `run.sh` passes the
  password and the hash key to the bridge process in its environment. They are
  never written into the rendered `/data/bridge.toml` and never logged.
- With `homeassistant`, the bridge reads the broker's registration, including
  the service account's password, from the Supervisor before each connection
  attempt. It keeps the password in memory only. It asks two other things of the
  Supervisor itself: its version, on which it rests whether the app knows who is an
  administrator, and, once, to show this app in the sidebar. The app holds no
  Supervisor API role.
- Through the Supervisor it also talks to Home Assistant's own API
  (`homeassistant_api: true`), with an administrator's rights. It uses it for
  the Biscuits in Home Assistant, to ask which version of its integration is
  loaded, to put up the notification about a restart, and to restart Home
  Assistant when an administrator presses the button.
- It reaches the Supervisor through a socket that a Supervisor of November 2026 or
  later puts into the container of every app. With an older one it uses the host's
  internal network and the token every app is started with.
- **MAC hash key.** In `hashed` mode the bridge replaces each MAC address with a
  keyed hash. Leave `mac_hash_key` empty and the app generates a random 256-bit
  key on first start and keeps it in `/data/mac_hash.key` (mode 600). Pseudonyms
  are then stable for this install and cannot be linked to any other install.
  Set the same `mac_hash_key` on several nodes only if their pseudonyms must be
  comparable. To rotate, stop the app and delete the file (or change the
  option): observations made after the rotation cannot be linked to earlier
  ones.
- The audit log of commands and the terms-acceptance ledger are written to `/data`,
  which is included in Home Assistant backups. So is the hash key: protect
  backups accordingly.
- The web UI opens from the app's page (**Open Web UI**) or its sidebar entry
  through ingress, which is what authenticates you. It opens on the Overview:
  your Biscuits first, then this node. **Live results** lists what a Biscuit
  hears while it scans, from memory: nothing there is saved, and a device is
  forgotten half an hour after it was last heard. The UI has no port on the
  host, and it refuses connections from anything but Home Assistant's ingress
  gateway, so another app on the same host cannot reach it.

## How CI covers this folder

Every pull request builds the image for `amd64` and `aarch64`, runs the bridge
and receiver test suites on the image's own interpreter, starts the app against
a real mutual-TLS broker, switches the receiver on and uploads to it with a
token issued through the UI, switches the radio on without a stick and looks at the user,
the profile and the environment of each of its programs, lets another machine join it, starts it as a first install and as a stock
install (the `homeassistant` profile against a plain broker announced by a
stand-in Supervisor, over the network with a token and over a socket without
one), has it install and remove the integration in a stand-in configuration
folder under its AppArmor profile, and scans the image for vulnerabilities. See
[testing](../docs/testing.md).
