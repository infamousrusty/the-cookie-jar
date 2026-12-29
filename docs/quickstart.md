# Quick start: The Cookie Jar on Home Assistant

From nothing to a Biscuit that scans from Home Assistant. There is one thing to
install, the app. It brings the integration that Home Assistant needs, and says
on its own pages what to do next. It needs Home Assistant 2026.3 or later,
and its Supervisor 2026.10.4 or later, which updates itself unless you switched
that off.

It was called Biscuit Recon on your Home Assistant? Begin with
[Coming from Biscuit Recon](#coming-from-biscuit-recon), before you update. What it
cannot do is on the page of [known limitations](known-limitations.md).

> Scope and lawful use: scanning/observation is the default. Offensive
> countermeasures are gated by three interlocks (see
> [legal-interlock.md](legal-interlock.md)). Deploy only within an authorised,
> lawful scope — see [legal-compliance.md](legal-compliance.md).

## 1. How a Biscuit is reached

**The Home Assistant host does not need a Bluetooth adapter.** Bluetooth proxies
are enough.

| Where the Biscuit is | How it is reached | What you need |
| --- | --- | --- |
| In range of an ESPHome Bluetooth proxy | Through Home Assistant, by The Cookie Jar's integration | A proxy with **active connections** |
| In range of the host itself | By the app directly, or through Home Assistant | A Bluetooth adapter in the host |

```mermaid
flowchart LR
    B1(["Biscuit"]) -. Bluetooth .-> P["ESPHome<br/>Bluetooth proxy"]
    B2(["Biscuit"]) -. Bluetooth .-> A["Bluetooth adapter<br/>in the host (optional)"]
    subgraph HOST["Home Assistant OS"]
        subgraph HA["Home Assistant"]
            INT["The Cookie Jar<br/>integration"]
            ENT["Device, entities,<br/>actions"]
            INT --> ENT
        end
        APP["The Cookie Jar app<br/>interface, uploads, map, MQTT"]
        APP -- "installs and updates" --> INT
        APP -- "scans and commands" --> INT
    end
    P -- network --> INT
    A --> INT
    A --> APP
    APP -. "MQTT (optional)" .-> BROKER["Broker"]
```

One program at a time holds a proxy, and that is Home Assistant. This is why the
app has a part that runs inside it
([ADR-0034](architecture/decisions/0034-one-product-the-app-installs-its-integration.md)).

## 2. Have a Bluetooth proxy in range

Skip this if you have one, or use an adapter in the host.

You need an ESP32 board (a plain ESP32 with a USB socket is the safe choice) and a USB
cable that carries data.

1. Connect the board to your computer and open
   [ESPHome's page for Bluetooth proxies](https://esphome.io/projects/?type=bluetooth_proxy)
   in a browser that can reach a USB device, such as Chrome or Edge on a computer.
2. Choose the board, press **Connect**, pick its port and let the page install the
   firmware. Then give it your Wi-Fi.
3. Home Assistant finds it: add it under **Settings → Devices & services**, where it shows
   as discovered. **Settings → Devices & services → Bluetooth** then lists it as a scanner.

If you use ESPHome already, any proxy with `bluetooth_proxy: active: true` will do, or
[this configuration](https://github.com/infamousrusty/the-cookie-jar/blob/main/esphome/bluetooth-proxy-node.yaml).

## 3. Install

### Home Assistant OS

1. [Add this repository to the app store](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Finfamousrusty%2Fthe-cookie-jar),
   install **The Cookie Jar** and start it.
   [The app's page](https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md)
   has the other ways.
   The first time it runs it adds itself to the sidebar and puts its integration
   into Home Assistant. On Home Assistant 2026.3, switch on **Advanced mode** in
   your user profile first: its store does not list an experimental app otherwise.
2. Open **The Cookie Jar** in the sidebar and choose **Devices**. It says that
   Home Assistant has to restart, which is when it loads an integration. Press
   **Restart Home Assistant**, and press again to confirm. That takes a minute or
   two, in which automations do not run. The page carries on by itself.
3. The page then offers **Add your Biscuit**: go on with
   [section 4](#4-add-a-biscuit).

Later updates of the app bring the integration with them, in the same version.
Home Assistant loads it at its next start, so after each update the app asks for
a restart in the same place, and once in Home Assistant's notifications. Until
then the one that is loaded keeps working.

To look after the integration yourself, set the app's option **Home Assistant
integration** to `leave`. A copy that came from the Marketplace, from HACS or by
hand is left alone in any case, and the app says when its version differs.

### Home Assistant without apps (Container)

The integration works without the app. You then have the Biscuit's device,
entities and actions, and not the interface, the uploads or the map.

1. Install it one of two ways:
   - [add this repository to the Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=infamousrusty&repository=the-cookie-jar&category=integration)
     (HACS before Home Assistant 2026.11) and download **The Cookie Jar**;
   - or unpack `the-cookie-jar-integration-<version>.zip` from a
     [release](https://github.com/infamousrusty/the-cookie-jar/releases) and copy
     its folder `the_cookie_jar` into the `custom_components` folder of your
     configuration.
2. Restart Home Assistant.
3. Add your Biscuit under **Settings → Devices & services → Add integration →
   The Cookie Jar**, as in [section 4](#4-add-a-biscuit).

The bridge can also run on a machine of its own and publish over MQTT:
[`bridge/README.md`](https://github.com/infamousrusty/the-cookie-jar/blob/main/bridge/README.md).

### MQTT, for a fleet or other software

Nothing above needs a broker. To publish what the app's own Biscuit hears, set
the option `mqtt_connection`:

- `homeassistant`: the Mosquitto broker app on the same host, as installed.
  Nothing else to set up. The connection is plain MQTT that stays inside the
  host, on an account every app on the host shares; it is not encrypted.
- `tls`: a broker with a certificate, on this host or another. Needs the CA
  certificate in `/ssl`, and `mqtt_host`, `mqtt_port`, `mqtt_username` and
  `mqtt_password` for the node's own account
  ([broker set-up](https://github.com/infamousrusty/the-cookie-jar/blob/main/homeassistant/mosquitto/README.md)). Use it when the broker is on another
  machine or the host runs apps you do not fully trust.
- No certificate, and a broker that is not the Mosquitto app (EMQX, or one
  elsewhere on your network): `tls` plus the hidden option `mqtt_plain_text`. Not
  encrypted, local network only; see "Plain MQTT to your own broker" on
  [the app's page](https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md).

What each protects, and what `homeassistant` leaves open, is on the same page and in
[security.md](security.md). Entities then appear by MQTT
discovery: see [mqtt-topics.md](mqtt-topics.md).

## 4. Add a Biscuit

Adding a Biscuit is a **claim**: you give details of the device, and Home
Assistant checks them against it before the set-up completes. A Biscuit that is
merely in range cannot be added. [onboarding.md](onboarding.md) has the full
model.

**First:**

1. **Flash** the node, if it did not come flashed: a DIY board (such as a XIAO
   ESP32-C5) takes the Biscuit firmware with its own flashing tool.
2. **Read its details** in the **Biscuit app**: the **firmware version** (such as
   `v1.7.52`) and the **serial number**. DIY units often show
   **Serial: `Not provisioned`**.
3. **Disconnect the Biscuit app.** A Biscuit accepts one connection at a time. From
   now on Home Assistant has it; to use the Biscuit app later, press
   **Release for 10 minutes** on the Biscuit's device page.

**Then:**

1. Press **Add your Biscuit** in the app, or go to **Settings → Devices &
   services**, where a Biscuit in range also shows as discovered.
2. Choose the Biscuit from the list, or type its address.
3. Enter the **firmware version**, which is always needed, and the **serial**. If
   the device shows `Not provisioned`, tick **Claim by MAC** instead. Home
   Assistant connects, reads both from the device, and adds it only if they match.
4. The Biscuit is now a device in Home Assistant, with scan buttons, sensors
   (Link, Scan state, **Last seen**, **Connection path**) and
   **Connectivity**. In the app it is under **Devices** and **Live results**. Home
   Assistant [stays connected to it](https://github.com/infamousrusty/the-cookie-jar/blob/main/custom_components/the_cookie_jar/README.md#staying-connected),
   and connects again by itself when it was away.

A Biscuit in range of the host's own adapter needs no claim to be used in the
app: under **Devices**, press **Connect** beside it in "This app's Bluetooth".

If the claim does not connect, the message says which of three things is wrong:

| Message | Meaning | What to do |
| --- | --- | --- |
| No adapter or proxy can hear this Biscuit | Home Assistant has no advertisement from that address | Check the address, power and range, and disconnect the phone app |
| Heard only through a scanner that cannot open connections | A proxy forwards the advertisement but offers no connection. Under **Settings → Devices & services → Bluetooth → Advertisement monitor** the device shows `connectable: false` | Put a proxy with **active connections** in range ([section 2](#2-have-a-bluetooth-proxy-in-range)), or set `bluetooth_proxy: active: true` in your own configuration. The listening node `esphome/cookie-jar-node.yaml` is passive by design and cannot carry the connection |
| A connectable adapter/proxy hears it, but the connection failed | The connection was attempted | Disconnect the phone app (one central at a time) and check the proxy has a free connection slot. The Home Assistant log has the reason |

A Biscuit that only a passive scanner hears is also **not auto-discovered**:
discovery needs a connectable advertisement. For *firmware/serial mismatch* or
*not readable*, see [onboarding.md](onboarding.md).

## 5. First run — accept the terms (only needed for offensive features)

Scanning works immediately. **Offensive countermeasures** require the
[three interlocks](legal-interlock.md). On first use for a device:

- **A Biscuit in Home Assistant:** **Settings → Devices & services → The Cookie
  Jar → Configure** → turn on *Enable attack commands* → you are shown the terms of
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

- The device's **Connectivity** binary sensor is `connected` while Home Assistant is
  connected to the Biscuit. It goes `disconnected` when a lost link is not back within
  45 seconds: this is how an installation with proxies notices a node going away.
- **Last seen** shows when data last arrived; **Connection path** shows whether
  it is reached via a proxy or a local adapter, and which scanner.
- Download **diagnostics** from the device page (personal data redacted) for
  troubleshooting.

## Common misconfigurations

| Symptom | Likely cause | Fix |
|--------|--------------|-----|
| Biscuit never discovered | No proxy/adapter in range, or phone app holds the single BLE central | Add a proxy in range; disconnect the phone app |
| The Biscuit app cannot connect | Home Assistant has the Biscuit, which takes one connection at a time | Press **Release for 10 minutes** on its device page in Home Assistant |
| Connects then drops repeatedly | Proxy out of range / overloaded | Add/rebalance proxies; check **Connection path** |
| Attack command refused `terms_not_accepted` | First-run terms not accepted for this device | Accept the terms (see §5) |
| Attack refused `attacks_disabled` | Master switch off | Enable it (requires terms first) |
| Attack refused `attack_requires_confirm` | Missing/incorrect per-command confirm | Pass `confirm` equal to the command key |
| The app keeps asking for a restart | Home Assistant did not come back with the new integration, or refused to restart because its configuration has an error | Check **Developer tools → YAML → Check configuration**, then restart from **Settings → System**. If it still asks, restart the app: it puts its integration back if something else removed it |
| The app says it could not install its integration | The reason is on the page and in the app's Log tab | See [the integration](https://github.com/infamousrusty/the-cookie-jar/blob/main/addon/README.md#the-home-assistant-integration) on the app's page |
| MQTT entities missing | A broker setting the app cannot use, or a broker it cannot reach | Open the app's web UI. A **Set-up needed** card names the option and the one fix (for a new install: `mqtt_connection` has not been chosen, code `MQTT-02`); correct it and restart the app, unless the card says it is checked again by itself. With no card, the Overview page shows whether the broker is connected and the log gives the cause; the bridge keeps retrying, so no restart is needed once that is fixed. See [connection behaviour](mqtt-topics.md#connection-behaviour) and [security.md](security.md) |

## Updating, and going back

### Before an update

Make a backup that has both halves of The Cookie Jar in it: in **Settings → System →
Backups**, make a manual backup and include Home Assistant's settings, its history, and the
app The Cookie Jar. The one that the update dialog offers has the app alone.

After the update the app asks for a restart of Home Assistant, which loads the integration
that came with it.

### Going back

The app store offers only the current version, so going back means restoring that backup,
both halves of it together:

1. In **Settings → System → Backups**, open the backup from before the update and
   restore Home Assistant's settings, its history and the app. Home Assistant
   restarts.
2. The app and its integration are the earlier version again. Everything else that was
   changed or recorded in Home Assistant since the backup is gone too, and Home Assistant
   itself is back at the version it had then.
3. Check that **Auto update** is off on the app's page, and leave its update alone
   until you want to try again.

## Coming from Biscuit Recon

Biscuit Recon was the integration's name before 1.0.0-alpha.10. It is now The
Cookie Jar, like the app. Do not remove the old one first: its settings are what
is carried over.

**Before you update:**

- Switch off **Auto update** on the app's page (**Settings → Apps → The Cookie
  Jar**), so that the update does not come before the backup.
- [Make a backup](#before-an-update) that has both halves in it. It is the only way
  back, and Biscuit Recon is set up again as it was when you restore it.

Then:

1. Update the app and open **Devices**.
2. Press **Restart Home Assistant** there, and again to confirm.
3. Press **Take over your Biscuit** and confirm in Home Assistant's dialog. With
   several Biscuits, do it once for each.
4. When every Biscuit has been taken over, remove the old integration's files:
   1. In the Marketplace or HACS, uninstall this repository, listed as **Biscuit
      Recon** or already as **The Cookie Jar**. Do not press **Update** there.
      If it says that something is still set up in it, cancel, and have it delete
      nothing. Look under **Settings → Devices & services**. If Biscuit Recon has
      an entry left, take that Biscuit over, or stop ignoring it if it is one you
      had ignored, and uninstall again. If it has none, the Biscuits you have just
      taken over are meant: go on with the next point.
   2. Delete the folder `custom_components/biscuit_recon` if it is still there, or
      if you had copied it by hand.
   3. Restart the app, which puts its integration back if the uninstall took it,
      and then restart Home Assistant.

| Stays | Changes |
| --- | --- |
| Entity ids, names, areas, labels and history | Actions are called `the_cookie_jar.…` instead of `biscuit_recon.…`: change them in automations, scripts and dashboard buttons |
| Options, the accepted terms, the audit log and the key for hashed addresses | The Biscuit's device is a new one in Home Assistant: choose it again where an automation names the device rather than an entity |
| | `sniff_pmkid_d` and `sniff_pmkid_dl` send deauthentication frames and are attacks now: they need attacks enabled, accepted terms and `confirm` with the same key, and are refused over MQTT. See [the command catalogue](command-catalogue.md) |
| | The state of "Last BT observation" and "Last Wi-Fi AP" is the time now, not the device or the network: an automation that used it reads [the attribute](https://github.com/infamousrusty/the-cookie-jar/blob/main/custom_components/the_cookie_jar/README.md#what-was-heard-last) |

Until step 4 is done, Home Assistant may show the Biscuit under **Discovered** as
Biscuit Recon again. Leave that card alone. **Ignore** would keep the old
integration in use, and the Marketplace would then refuse to uninstall it.

A Biscuit that has been taken over is no longer set up in Biscuit Recon, so there is no
way back but [that backup](#going-back).

### Without the app

The order matters, because the Marketplace refuses to update
an integration whose name has changed and tells you to uninstall it first. Do not
delete your Biscuits for that: their settings, history and names would not be
carried over completely.

1. Copy the new integration in by hand, from the release's zip as
   [above](#home-assistant-without-apps-container), beside the old one.
2. Restart Home Assistant, and add **The Cookie Jar** under **Settings → Devices &
   services**. It offers to take each Biscuit over.
3. Remove the old one's files as in steps 4.1 and 4.2. Your copy in
   `custom_components/the_cookie_jar` has to be there afterwards: put it back if it
   went with them. To have the Marketplace update it from then on, download **The
   Cookie Jar** there: it replaces your copy, and your Biscuits stay set up.
4. Restart Home Assistant.
