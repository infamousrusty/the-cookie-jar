# Quick start — install & deploy on Home Assistant

An end-to-end walkthrough for getting a Biscuit onto Home Assistant (HA). It
covers the two deployment paths, how to choose between them, installing, pairing
a Biscuit, and the first-run legal interlock.

> Scope and lawful use: scanning/observation is the default. Offensive
> countermeasures are gated by three interlocks (see
> [legal-interlock.md](legal-interlock.md)). Deploy only within an authorised,
> lawful scope — see [legal-compliance.md](legal-compliance.md).

## 1. Choose your path: adapter vs proxy-only

There are two ways to reach a Biscuit from HA. **You do not need a Bluetooth
adapter on the HA host** — a proxy-only deployment is first-class.

```mermaid
flowchart TD
    Q0{"Does the HA host have a<br/>working Bluetooth adapter?"}
    Q0 -- "No" --> PROXY["Proxy-only path"]
    Q0 -- "Yes" --> Q1{"Want native HA entities,<br/>or the fleet bridge + web UI + MQTT?"}
    Q1 -- "Native HA entities" --> INTEG["Custom integration<br/>(local adapter)"]
    Q1 -- "Fleet bridge / web UI / MQTT" --> ADDON["Add-on<br/>(The Cookie Jar)"]
    PROXY --> INTEG2["Custom integration<br/>+ ESPHome Bluetooth Proxy"]

    classDef pick fill:#1f6feb22,stroke:#1f6feb,color:#c9d1d9;
    class INTEG,INTEG2,ADDON pick;
```

| Path | Needs host BT adapter? | Install | Best for |
|------|------------------------|---------|----------|
| **Proxy-only** (recommended where you have ESPHome proxies) | No | Custom integration `biscuit_recon` + an ESPHome Bluetooth Proxy node | Distributed coverage, no host radio, native HA device + entities |
| **Local adapter — integration** | Yes | Custom integration `biscuit_recon` | A single host with its own adapter, native HA entities |
| **Local adapter — add-on** | Yes | Add-on `The Cookie Jar` | Fleet model with the bridge web UI and MQTT topic tree |

## 2. Topology

### Proxy-only / local-adapter via the custom integration

```mermaid
flowchart LR
    B1(["Biscuit #1"]) -. BLE GATT .-> P1["ESPHome<br/>Bluetooth Proxy"]
    B2(["Biscuit #2"]) -. BLE GATT .-> P1
    B3(["Biscuit #3"]) -. BLE GATT .-> HCI["Local adapter<br/>(optional)"]
    P1 -- "active connection<br/>(Wi-Fi/LAN)" --> HA
    HCI --> HA
    subgraph HA["Home Assistant"]
        INT["biscuit_recon<br/>custom integration"]
        DEV["Device + sensors,<br/>connectivity, diagnostics"]
        INT --> DEV
    end
```

### Add-on (local adapter) via BLE→MQTT bridge

```mermaid
flowchart LR
    B(["Biscuit"]) -. BLE GATT .-> ADDON
    subgraph HOST["HA host (with Bluetooth adapter)"]
        ADDON["The Cookie Jar add-on<br/>(BLE ⇄ MQTT, web UI via ingress)"]
    end
    ADDON -- "MQTT (TLS, or inside the host)" --> BROKER["Mosquitto broker"]
    BROKER --> HA["Home Assistant<br/>(MQTT discovery entities)"]
```

## 3. Install

### Path A — Proxy-only (custom integration + ESPHome proxy)

1. **Flash an ESPHome Bluetooth Proxy.** Use `esphome/bluetooth-proxy-node.yaml`
   (or any ESP32 Bluetooth Proxy) and adopt it in HA. Place it within BLE range
   of your Biscuits. Confirm HA's **Settings → Devices & services → Bluetooth**
   shows the proxy as a scanner.
2. **Install the integration.**
   [Add this repository to HACS](https://my.home-assistant.io/redirect/marketplace_repository/?owner=infamousrusty&repository=the-cookie-jar&category=integration)
   and download **Biscuit Recon**, or copy `custom_components/biscuit_recon/`
   into your HA `config/custom_components/` directory. Then restart HA.
3. Continue at [§4 Pair a Biscuit](#4-pair-claim-a-biscuit).

### Path B — Local adapter, custom integration

1. Ensure the HA host's Bluetooth adapter is enabled (**Settings → Devices &
   services → Bluetooth**).
2. Install the integration as in Path A step 2, and restart HA.
3. Continue at [§4 Pair a Biscuit](#4-pair-claim-a-biscuit).

### Path C — Add-on (local adapter, bridge + MQTT)

1. For the `ble` transport the HA host needs a working Bluetooth adapter.
   Without one the app runs and shows the `BLE-01` set-up finding.
2. [Add this repository to the app store](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Finfamousrusty%2Fthe-cookie-jar)
   and install **The Cookie Jar**. `addon/README.md` has the other ways. On Home
   Assistant 2026.3 or earlier, switch on **Advanced mode** in your user profile
   first: its store does not list an experimental app otherwise.
3. Choose how the app reaches its MQTT broker with the `mqtt_connection`
   option. Until you do, the app runs, connects to nothing and shows the
   choice on a **Set-up needed** card.
   - `homeassistant`: the Mosquitto broker app on the same host, as
     installed. Nothing else to set up. The connection is plain MQTT that
     stays inside the host, on an account every app on the host shares; it is
     not encrypted.
   - `tls`: a broker with a certificate, on this host or another. Needs the
     CA certificate in `/ssl`, and `mqtt_host`, `mqtt_port`, `mqtt_username`
     and `mqtt_password` for the node's own account
     (broker set-up: `homeassistant/mosquitto/README.md`). This is the
     profile to use when the broker is on another machine or the host runs
     apps you do not fully trust.
   - No certificate, and a broker that is not the Mosquitto app (EMQX, or
     one elsewhere on your network): `tls` plus the hidden option
     `mqtt_plain_text`. Not encrypted, local network only; see
     "Plain MQTT to your own broker" in `addon/README.md`.

   What each protects, and what `homeassistant` leaves open, is in
   `addon/README.md` and [security.md](security.md).
4. Set `node_id`, the privacy mode and `legal_region`, and start the app.
   Its sidebar entry, which it adds the first time it runs, or **Open Web UI**
   on the app's page opens the interface on the Overview, which lists your
   Biscuits. Once you have connected one (section 4 below), **Live results**
   shows what it hears while it scans.
5. Entities appear via MQTT discovery. See [mqtt-topics.md](mqtt-topics.md).

## 4. Pair (claim) a Biscuit

Adding a Biscuit is a **claim**: you must know the device's serial number, which
Home Assistant verifies against the device before setup completes. In-range
Biscuits can appear as discovered, but one can't be added without its serial.
See [onboarding.md](onboarding.md) for the full model.

**Prerequisites (do these first):**

1. **Flash** your node with its respective flashing tool (factory Biscuits ship
   flashed; DIY/XIAO ESP32-C5 nodes use the Biscuit firmware flasher). For a
   recon node you can use `esphome/biscuit-recon-node.yaml`.
2. **Read the device details.** Add the device in the **Biscuit app first** and
   note its **firmware version** (e.g. `v1.7.52`) and **serial number** (and BLE
   MAC). DIY units often show **Serial: `Not provisioned`**.
3. **Disconnect** the Biscuit app — only one BLE central may talk to a Biscuit
   at a time, so the app must be disconnected before Home Assistant can connect.

**Claim in Home Assistant (Paths A/B):**

1. Power the Biscuit on near a proxy or the local adapter; its BLE service is
   auto-discovered under **Settings → Devices & services** (or use **Add
   integration → Biscuit Recon → by address**).
2. **Configure** the discovered **Biscuit** → enter the **firmware version**
   (always required), and the **serial** — or, if the device shows
   `Not provisioned`, tick **Claim by MAC** and leave the serial blank. HA
   connects, reads the values over GATT, and completes setup only if they match.
3. A device (showing its firmware and serial for identification) with sensors
   (Link, Scan state, Last BT/AP, **Last seen**, **Connection path**) and a
   **Connectivity** binary sensor is created.

If the claim does not connect, the message says which of three things is wrong:

| Message | Meaning | What to do |
| --- | --- | --- |
| No adapter or proxy can hear this Biscuit | Home Assistant has no advertisement from that address | Check the address, power and range, and disconnect the phone app |
| Heard only through a scanner that cannot open connections | A proxy forwards the advertisement but offers no connection. Under **Settings → Devices & services → Bluetooth → Advertisement monitor** the device shows `connectable: false` | Put a proxy with **active connections** in range: `esphome/bluetooth-proxy-node.yaml`, or `bluetooth_proxy: active: true` in your own configuration. `esphome/biscuit-recon-node.yaml` is passive by design and cannot carry the connection |
| A connectable adapter/proxy hears it, but the connection failed | The connection was attempted | Disconnect the phone app (one central at a time) and check the proxy has a free connection slot. The Home Assistant log has the reason |

A Biscuit that only a passive scanner hears is also **not auto-discovered**:
discovery needs a connectable advertisement. For *firmware/serial mismatch* or
*not readable*, see [onboarding.md](onboarding.md).

**Add-on (Path C):** open the web UI, go to **Devices**, pick the Biscuit from
the list under "This app's Bluetooth", and connect. A Biscuit that Home
Assistant already reaches (Path A or B) is listed there too, under "Through
Home Assistant", with nothing to pair: it can be scanned at once.

## 5. First run — accept the terms (only needed for offensive features)

Scanning works immediately. **Offensive countermeasures** require the
[three interlocks](legal-interlock.md). On first use for a device:

- **Integration:** **Settings → Devices & services → Biscuit Recon →
  Configure** → turn on *Enable attack commands* → you are shown the terms of
  use for your region. Enter who is accepting and tick accept. This records a
  permanent, auditable acceptance for that device.
- **App, on its own Bluetooth:** not possible yet. The app has no step that shows
  the terms and records the acceptance, so every offensive command is refused
  there (`terms_not_accepted`), whatever `attacks_enabled` says. Scanning is not
  affected. A Biscuit that needs them is reached through the integration.
- **Standalone bridge, from a checkout of this repository:** in `bridge/`, with
  the bridge's own configuration and environment, run
  `python -m biscuit_bridge.accept_terms --config bridge.toml --accept --by "<name/role>"`,
  then set `[attacks].enabled = true`.

After that, every offensive command still needs its per-command confirmation.
What the commands are, and which of them the interlocks do not cover, is in
[what the commands can do](command-catalogue.md#what-the-commands-can-do).

## 6. Verify health (avoid misconfiguration)

- The device's **Connectivity** binary sensor is `connected` when the Biscuit is
  reachable and recently seen; it goes `disconnected` if the Biscuit drops —
  this is how a proxy-only deployment notices a node going away.
- **Last seen** shows when data last arrived; **Connection path** shows whether
  it is reached via a proxy or a local adapter, and which scanner.
- Download **diagnostics** from the device page (personal data redacted) for
  troubleshooting.

## Common misconfigurations

| Symptom | Likely cause | Fix |
|--------|--------------|-----|
| Biscuit never discovered | No proxy/adapter in range, or phone app holds the single BLE central | Add a proxy in range; disconnect the phone app |
| Connects then drops repeatedly | Proxy out of range / overloaded | Add/rebalance proxies; check **Connection path** |
| Attack command refused `terms_not_accepted` | First-run terms not accepted for this device | Accept the terms (see §5) |
| Attack refused `attacks_disabled` | Master switch off | Enable it (requires terms first) |
| Attack refused `attack_requires_confirm` | Missing/incorrect per-command confirm | Pass `confirm` equal to the command key |
| MQTT entities missing (add-on) | A broker setting the app cannot use, or a broker it cannot reach | Open the app's web UI. A **Set-up needed** card names the option and the one fix (for a new install: `mqtt_connection` has not been chosen, code `MQTT-02`); correct it and restart the app, unless the card says it is checked again by itself. With no card, the Overview page shows whether the broker is connected and the log gives the cause; the bridge keeps retrying, so no restart is needed once that is fixed. See [connection behaviour](mqtt-topics.md#connection-behaviour) and [security.md](security.md) |
