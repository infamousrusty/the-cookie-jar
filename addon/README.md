# The Cookie Jar — Home Assistant app (add-on)

Packages the `bridge/` package (BLE↔MQTT) as a Home Assistant OS app with an
ingress web UI for seeing, selecting and managing Biscuit devices, and the
`receiver/` package as an optional second service that accepts wardrive
uploads from nodes over HTTPS. It is the runtime the unified platform grows
into ([roadmap](../docs/ROADMAP.md)).

Home Assistant renamed add-ons to *apps* in 2026; the two words mean the same
thing here.

## Install

The Supervisor pulls a pre-built image,
`ghcr.io/infamousrusty/the-cookie-jar-addon:<version>`, for `amd64` and
`aarch64`. Each release builds it, runs the tests inside it, scans it and
signs it; see [image publishing](../docs/security/image-publishing.md) for how
to verify one.

1. In Home Assistant open **Settings**, then **App store**, and choose
   **Repositories** from the three-dot menu.
2. Add `https://github.com/infamousrusty/the-cookie-jar` and close the dialog.
3. Install **The Cookie Jar** from the new repository's section.

The host needs outbound access to `github.com` and `ghcr.io`. Updates are
offered by the Supervisor. For a short while after a release the new version
is listed before its image has been pushed: an update that fails on the pull
works when retried.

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
host needs outbound access to `ghcr.io` and `pypi.org`. A local install and a
repository install are separate apps with separate `/data`; use one.

To build from a checkout, run `scripts/stage_addon.sh` (it copies the bridge
and receiver packages into `addon/rootfs/`, which the Dockerfile expects), copy
the `addon/` folder to the host as `the_cookie_jar/` and delete the `image:`
line from its `config.yaml`.

> **Renamed from `biscuit_bridge`.** The Supervisor keys an app's `/data` by its
> slug, so an existing `biscuit_bridge` install is a different app: uninstall
> it, install this one and re-enter the options. No release shipped the old
> slug, so only development installs are affected.

## Requirements on the host

- A working **Bluetooth adapter** (BLE). The app reaches BlueZ over the host
  D-Bus (`host_dbus: true`).
- An **MQTT broker over TLS** (the Mosquitto app, or another broker) with a
  per-node account and the fleet CA certificate in `/ssl`. See
  [`../homeassistant/mosquitto/`](../homeassistant/mosquitto/README.md); its
  reference configuration and ACL are what CI tests this app against. For the
  EMQX app, whose name on the host is `a0d7b954-emqx` rather than
  `core-mosquitto`, see [`../homeassistant/emqx/`](../homeassistant/emqx/README.md).

## Options

| Option | Meaning |
| --- | --- |
| `transport` | `ble` (default) or `uart` (optional passive tap) |
| `node_id` / `name` | Node identity: topic root and Home Assistant device name |
| `mqtt_host` / `mqtt_port` / `mqtt_username` | Broker connection. TLS is always on |
| `mqtt_password` | The node's broker password. Masked in the UI |
| `mqtt_ca_cert` | CA certificate that signed the broker's certificate. Default `/ssl/mqtt-ca.crt`. The file must exist: the app does not start without it |
| `mqtt_client_cert` / `mqtt_client_key` | Optional. This node's certificate and key under `/ssl`, for a broker that requires mutual TLS. Set both or neither; the key must not be passphrase-protected |
| `mac_mode` | `raw` / `hashed` (default) / `truncated` data-minimisation mode |
| `mac_hash_key` | Optional. See below. Masked in the UI |
| `min_rssi` | RSSI floor (dBm) |
| `drop_randomised` | Drop randomised (locally administered) MAC addresses |
| `ble_discover_interval` | Seconds between device re-scans |
| `legal_region` | Terms variant for this node: `uk_eu`, `us` or `international` (default). A country code or locale is accepted |
| `attacks_enabled` | Master switch for offensive commands. Off by default; each use still needs the recorded terms acceptance and a per-invocation confirmation |
| `receiver_enabled` | Run the upload receiver. Off by default. See below |
| `receiver_tls_cert` / `receiver_tls_key` | The certificate (full chain) and key the upload port serves, under `/ssl`. Defaults `/ssl/fullchain.pem` and `/ssl/privkey.pem`, where the Let's Encrypt app writes them |
| `receiver_retention_days` | Uploads and what was indexed from them are deleted after this many days (1 to 365, default 14) |
| `receiver_trusted_proxies` | Addresses or CIDR ranges of reverse proxies in front of the upload port. Only their `X-Forwarded-For` is believed. Empty by default |

### If the app stops straight after starting

The Log tab says why on one line. A line that begins `run.sh: error:` names the
option and the path that is wrong, most often `mqtt_ca_cert` pointing at a file
that is not in `/ssl` yet. A line with `configuration error:` comes from the
bridge and names its own setting (`mqtt.ca_cert` is the option `mqtt_ca_cert`):
the file is there but is not a PEM certificate, or the client certificate and
key do not belong together. Correct the option or the file and start the app
again.

### The upload receiver

Nodes that record a wardrive and upload it afterwards send it here, each with
its own bearer token. The receiver is a separate program from the bridge, with
its own listener: it is not part of the web UI and does not go through ingress.
[`../receiver/README.md`](../receiver/README.md) describes what it checks and
stores.

It is off until you do three things:

1. **Give it a certificate.** It serves HTTPS only; there is no option for
   plain HTTP. Put a certificate and key under `/ssl` and point the two options
   at them. Without them the receiver says so in the log and stays stopped,
   and the rest of the app runs as before.
2. **Set `receiver_enabled`** and, under **Network**, give port `8443/tcp` a
   host port. Until you do, nothing outside the host can reach it.
3. **Register each node** under **Upload nodes** in the app's interface. The
   token is shown once: store it on the node. A lost token is replaced by
   rotating it there.

A node then uploads to
`https://<host>:<port>/api/biscuit_wardrive/v1/ingest` with
`Authorization: Bearer <token>`.

Once it is on, Home Assistant gains a second device, "<node name> upload
receiver", with the receiver's counters: uploads and observations held, nodes
registered, archive size and share of its limit, and whether it is running.
They are counts only: no node name, token, address or position is published.
One of them, **Retention problem**, turns on if a retention run could not
delete something that was due; build an alert on it. Switching the receiver
off again removes the device's entities.
[`../docs/mqtt-topics.md`](../docs/mqtt-topics.md) lists them.

The receiver runs under the app's supervisor beside the bridge. If it crashes
it is restarted; if it crashes five times in a minute it is left stopped and
the log says so, and the bridge keeps running either way. A change to its
options takes effect when the app restarts. Its archive, index and node
credentials (stored as digests) are in `/data/receiver`, so they are part of
Home Assistant backups.

Exposing the port to the internet is your decision. The receiver authenticates
every upload, locks out an address after repeated failures and limits sizes and
rates, but it has no limit on the number of simultaneous connections: for an
internet-facing port, put a reverse proxy in front and list it in
`receiver_trusted_proxies`.

### Secrets and state

- The Supervisor stores options, including the two masked ones, in
  `/data/options.json`, which only this app can read. `run.sh` passes the
  password and the hash key to the bridge process in its environment. They are
  never written into the rendered `/data/bridge.toml` and never logged.
- **MAC hash key.** In `hashed` mode the bridge replaces each MAC address with a
  keyed hash. Leave `mac_hash_key` empty and the app generates a random 256-bit
  key on first start and keeps it in `/data/mac_hash.key` (mode 600). Pseudonyms
  are then stable for this install and cannot be linked to any other install.
  Set the same `mac_hash_key` on several nodes only if their pseudonyms must be
  comparable. To rotate, stop the app and delete the file (or change the
  option): observations made after the rotation cannot be linked to earlier
  ones.
- The attack audit log and the terms-acceptance ledger are written to `/data`,
  which is included in Home Assistant backups. So is the hash key: protect
  backups accordingly.
- The web UI opens from the app's panel through ingress, which is what
  authenticates you. The UI has no port on the host, and it refuses
  connections from anything but Home Assistant's ingress gateway, so another
  app on the same host cannot reach it.

## How CI covers this folder

Every pull request builds the image for `amd64` and `aarch64`, runs the bridge
and receiver test suites on the image's own interpreter, starts the app against
a real mutual-TLS broker, switches the receiver on and uploads to it with a
token issued through the UI, and scans the image for vulnerabilities. See
[testing](../docs/testing.md).
