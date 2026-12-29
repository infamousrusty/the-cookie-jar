# The Cookie Jar

[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/infamousrusty/the-cookie-jar/badge)](https://scorecard.dev/viewer/?uri=github.com/infamousrusty/the-cookie-jar)

See, scan with and look after your **Biscuits** from Home Assistant: what they
hear over Bluetooth and Wi-Fi, live and on a map, one of them or a fleet. It is
one app to install. A Biscuit is reached through the Bluetooth proxies you may
already have, or a Bluetooth adapter in the host, and reports over an
authenticated connection.

This is the practical follow-on to the firmware analysis in
`firmware/c5-eval/` (two-MCU Biscuit: ESP32-C5 Wi-Fi + ESP32 WROOM BLE, joined
by a UART bridge). It is for **lawful use within an authorised scope** — your
own estate, a documented security engagement, or permitted research. Read
[`docs/legal-compliance.md`](docs/legal-compliance.md) first.

## What's here

```text
addon/                the app: image, options, security profile, and the installer of the integration
bridge/               the app's main program: interface, Bluetooth, MQTT bridge (Python, tested)
receiver/             the app's upload receiver for wardrives
sdr/                  the software radio: in the app, or with Docker Compose on a machine of its own
custom_components/    the integration, which the app installs into Home Assistant
docs/                 architecture, BLE protocol ref, command catalogue, MQTT schema, provisioning/OTA, security, compliance
homeassistant/        Mosquitto and EMQX (TLS) setup + ACLs, HA config/package, dashboard
esphome/              Bluetooth proxy and scanner node configs
firmware/             the project's listener and 802.15.4 sniffer for ESP32 boards, and the static firmware
                      analysis this design is grounded in
```

## Quick start

On Home Assistant OS, 2026.3 or later, with a Biscuit in range of a Bluetooth
proxy that allows active connections:

1. [Add this repository to the app store](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Finfamousrusty%2Fthe-cookie-jar),
   install **The Cookie Jar** and start it. It adds itself to the sidebar and
   starts with the host from then on. It also puts its integration into Home
   Assistant, which is the part that holds the Bluetooth connection. On Home
   Assistant 2026.3, switch on **Advanced mode** in your user profile first: its
   store does not list an experimental app otherwise.
2. Open **The Cookie Jar** in the sidebar, then **Devices**, and press **Restart
   Home Assistant**. Home Assistant loads the integration when it starts.
3. Back in the app, press **Add your Biscuit**
   ([what it asks for](docs/onboarding.md)).
4. Choose **Live results** and press **Scan Wi-Fi** or **Scan Bluetooth**.

No broker is needed for that. For a Biscuit in range of the host's own Bluetooth
adapter, step 1 is enough: press **Connect** beside it under **Devices**, then
step 4. [`docs/quickstart.md`](docs/quickstart.md) has the longer version, and
Home Assistant without apps (Container).

**Coming from Biscuit Recon?** That was the integration's name before
1.0.0-alpha.10. [Make a backup first](docs/quickstart.md#coming-from-biscuit-recon):
it is the only way back. Then update the app, restart Home Assistant when it asks,
and press **Take over your Biscuit**. Entity ids, history and options stay.

**Something does not work?** Look at the [known limitations](docs/known-limitations.md)
first, then [say so](https://github.com/infamousrusty/the-cookie-jar/issues/new/choose).
The [first beta](docs/beta.md) is being prepared; the page says what it will cover.

### Which Home Assistant

The current release and the nine before it are supported: 2026.3 or later, today.
Every change is tested on the oldest of them and on the current one, and the beta
of the next one is tried before it is released. **Use 2026.12.2 or later**: it is
[a critical security update](https://www.home-assistant.io/blog/2026/12/11/critical-security-update-in-home-assistant-2026-12-2/)
of Home Assistant itself.

Use a host with 2 GB of memory or more. The app takes about 100 MiB of it, and up to
170 MiB more while it stores a file that was uploaded.

## One product, two halves

Home Assistant keeps its Bluetooth proxies to itself: only an integration can
connect through them. So The Cookie Jar is an app and an integration, released
together under one version. The app installs the integration and keeps it up to
date ([ADR-0034](docs/architecture/decisions/0034-one-product-the-app-installs-its-integration.md)).

| What you can do | In the app | In Home Assistant |
| --- | --- | --- |
| Reach a Biscuit through a Bluetooth proxy | through the integration | the integration holds the link |
| Reach a Biscuit with the host's own adapter | yes | with an adapter |
| Scan, and run the documented commands | **Devices**, **Live results** | buttons and actions of the Biscuit's device |
| See what a Biscuit hears, as it hears it | **Live results** | when a device and a network were last heard, and which, as sensors that you switch on |
| Attack commands on your own equipment, behind [three interlocks](docs/legal-interlock.md) | **Devices**, for a Biscuit that the integration holds | actions |
| Automations, dashboards, history | | entities and actions |
| Wardrive uploads, observations, map, export | yes ([receiver](receiver/README.md)) | counters, and an event for a new device if you want it |
| Publish over MQTT, for a fleet or other software | yes ([topics](docs/mqtt-topics.md)) | entities by MQTT discovery |

A board you flash yourself can also be an **ESPHome node** (`esphome/`): a
Bluetooth proxy that Biscuits are reached through, or a scanner of its own. The
board then no longer runs the Biscuit's firmware.

See [`docs/architecture.md`](docs/architecture.md) for the full design and
[`docs/biscuit-ble-protocol.md`](docs/biscuit-ble-protocol.md) for the confirmed
command grammar and its sources.

### A fleet

1. **Broker:** set up Mosquitto with TLS, per-node credentials and ACLs —
   [`homeassistant/mosquitto/README.md`](homeassistant/mosquitto/README.md).
   On EMQX, the same posture is in
   [`homeassistant/emqx/README.md`](homeassistant/emqx/README.md).
2. **Home Assistant:** merge the snippets in
   [`homeassistant/configuration.yaml`](homeassistant/configuration.yaml),
   drop in the fleet package and the dashboard, and connect the
   MQTT integration to the broker over TLS.
3. **Nodes:** pick a route per unit —
   - An ESPHome node: configure and flash [`esphome/cookie-jar-node.yaml`](esphome/cookie-jar-node.yaml).
   - A stock Biscuit: the app ([`addon/`](addon/)), or the bridge on a machine
     of its own ([`bridge/README.md`](bridge/README.md)).
4. **Verify & comply:** run the hardening checklist in
   [`docs/security.md`](docs/security.md) and the compliance checklist in
   [`docs/legal-compliance.md`](docs/legal-compliance.md).

## Design principles

- **Security-first.** TLS with verification to your own broker, credentials and
  access rules per node, and an app that the kernel confines. Plain MQTT is used
  only where you choose it, inside the host or on the local network, and is shown
  as such ([security](docs/security.md)). The Biscuit ESP-NOW mesh's shared static
  key is **not** used as a trust boundary; every node is treated as an untrusted
  host.
- **Data minimisation by default.** The addresses of Bluetooth devices and Wi-Fi
  clients are hashed, weak signals dropped, and retention is short: observations
  are personal data ([what is stored](docs/legal-compliance.md)).
- **Known commands only.** Nothing is sent but the firmware's own commands that
  are in [the catalogue](docs/command-catalogue.md), with every argument checked.
  **They include attacks**, which are off by default and need three separate
  steps; some other commands transmit too. Read
  [what the commands can do](docs/command-catalogue.md#what-the-commands-can-do)
  before you connect a Biscuit.

## Status

Pre-release (alpha), built and tested without a real Biscuit in the loop: read the
[release notes](CHANGELOG.md) before an update. The automated tests cover the
bridge and its interface, the upload receiver, the integration inside a real Home
Assistant core and how the app installs it, and the app's image against a real
broker ([testing](docs/testing.md)). Still open on hardware: a run from end to end
with a Biscuit on the app's own Bluetooth, a claim by a provisioned serial number,
and the ESP32-C5 as an ESPHome node. What comes next is on the
[roadmap](docs/ROADMAP.md).
