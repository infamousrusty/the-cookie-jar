# Biscuit command catalogue & attack gating

The full documented command set copied from the Biscuit firmware's Terminal
Commands reference (supplied by the device owner), grouped by category, with the
safety controls this build enforces. Six types of `sniffbt` are not in that
reference and were read from the published firmware. The machine-readable source
of truth is `bridge/biscuit_bridge/catalogue.py`.

Commands are sent over the documented BLE grammar `CMD:<command>:<params>`
(see `biscuit-ble-protocol.md`). Attack entries are refused over MQTT
(`attack_not_accepted_over_mqtt`; ADR-0014, rule 7). They run through the Home
Assistant integration, with its action `the_cookie_jar.run_command` or from the
app's interface for a Biscuit the integration reaches, and from the interface of
a standalone bridge. Over MQTT, run any other entry with:

```json
{"command":"run","key":"<catalogue key>","args":"<optional params>"}
```

## What the commands can do

The catalogue holds **64 commands, and 26 of them are attacks**:
deauthentication and two other attacks on Wi-Fi clients (bad message,
association sleep), two PMKID captures that send deauthentication frames, floods
of beacons, probes and Bluetooth advertisements, a spoofed AirTag, and evil
portal and karma, with fetching the pages of a portal and reading the
credentials it has collected. Attacks are **off by default**.
Each one needs three things: the terms of use accepted for that device, the
master switch on, and a confirmation that repeats the command's own key
([the three interlocks](legal-interlock.md)). None is taken over MQTT, and none
starts by itself.

**The interlocks cover those 26 commands only.** The other 38 run when someone
with access asks for them:

- **11 of them transmit**, although the catalogue does not class them as attacks:
  five network scanners (`scan_ping`, `scan_arp`, `scan_ports`, `scan_ssh`,
  `scan_telnet`) and six wardriving modes (`wardrive`, `wardrive5g`, `btwardrive`,
  `flockwardrive`, `btflockwardrive`, `wardriveall`).
- **7 manage the Biscuit** or end an attack, and are written to the audit log:
  `fw_updateall`, `bond_clearall`, `portal_list`, `portal_stop`,
  `portal_clearcreds`, `portal_delete` and `karma_stop`. With `fw_updateall` the
  Biscuit sends firmware to its nodes, so that one transmits too.
- The other 20 listen, or stop a scan. The Bluetooth scans among them also send
  the ordinary request for more details to the devices they hear, as a phone does
  (read from the firmware). Those that capture handshakes or packets are written to
  the audit log as well: `sniff_pmkid`, `sniff_pmkid_channels` and `packetmonitor`.

Who has access is decided elsewhere: in the app by Home Assistant's ingress,
through the integration by who can sign in to Home Assistant, and over MQTT by
the broker ([security](security.md)). The attack commands cannot be armed on the
app's own Bluetooth path yet, because the app has no step that records the
acceptance of the terms; through the Home Assistant integration they can.

## Argument syntax and validation

`args` is a comma-separated list of `name=value` pairs. Each catalogue command
declares exactly which parameters it accepts and the allowed shape of each
value; the planner rejects any parameter a command does not declare and any
value that fails its rule, and only composes a BLE frame from validated values.

A command's *identity* parameters (e.g. `type=deauth,mode=basic` for
`atk_deauth_basic`) are fixed and **cannot** be set through `args`, so no
argument can turn one command into another. Value rules:

| kind | accepts |
|---|---|
| enum | one of a fixed allow-list (e.g. `sniffbt` `type`) |
| bool | `true` / `false` |
| mac | `AA:BB:CC:DD:EE:FF` |
| channel | a Wi-Fi channel 1–196 |
| channels | up to 14 channels, e.g. `1,6,11` |
| hex | even-length hex payload |
| file | a bare filename (no path separators, no `..`) |
| ssid / ssids | one SSID, or `;`-separated SSIDs (≤32 bytes each) |
| targets | `;`-separated records of `,`-separated MAC/channel/SSID fields |

Values may not contain control characters or exceed the per-value and per-frame
length limits, so nothing an operator types can inject a second command.

## Safety controls (owner's handling rules)

1. **Attacks are off the default surface.** Scanning/observability is the
   default; offensive commands are a separate, gated set.
2. **Master switch.** Attacks require `attacks.enabled = true` (add-on option
   `attacks_enabled`, env `ATTACKS_ENABLED`). Default **off**.
3. **Explicit per-invocation confirmation.** Even with the master switch on,
   every attack command must carry `"confirm": "<the exact catalogue key>"`.
   Missing/wrong confirm → refused. The fleet package's `biscuit_attack_arm` flag
   and fire script date from before attacks were refused over MQTT: the script
   sends that way, so what it sends is refused.
4. **Audit log.** Every attack, capture or managing command is written to an
   append-only audit log (`attacks.audit_log`, default
   `/config/biscuit-audit.log`) and to the add-on log before it is sent, and so
   is a refusal by the bridge's command loop or by the integration.

These are defence in depth: the master switch, the per-invocation confirm, and
the audit log are independent. The bridge emits only the commands in this
catalogue; it never automates attacks or fires them from a trigger.

## Categories

Legend: **gated** = attack (master switch + confirm + audit); *audit* = logged;
`active` = transmits/probes; `capture` = captures credential/handshake material.

### Bulk Firmware

| key | command | notes |
|---|---|---|
| `fw_updateall` | `updateall` | *audit* — updates all nodes |

### Wi-Fi Scanning (default surface)

`scan_ap` `scanap` · `scan_sta` `scansta` · `scan_all` `scanall` ·
`sniff_beacon` · `sniff_probe` · `sniff_deauth` · `sniff_pwn` ·
`sniff_pinescan` · `sniff_multissid` · `sniff_pmkid` (`capture`) ·
`sniff_pmkid_channels` (`channels=…`, `capture`) · `packetmonitor` (`capture`) ·
`packetcount` (`DATA:STATS` statistics) · `channelanalyze` ·
`stopscan` · `stopscan_f` (`-f`).

`sniff_pwn` hears what a Pwnagotchi says of itself, and `packetcount` counts
frames. Neither records a handshake, so they are no longer marked `capture`.

### Device management

`bond_clearall` (`bondclearall`, *audit*) — clears every phone bond stored on
the Biscuit, then disconnects.

### Wi-Fi Scanners (active)

`scan_ping` `scan_arp` `scan_ports` `scan_ssh` `scan_telnet` — all `active`. The
Biscuit has to join a network first, and takes its name and password with the
command (`SSID,PASSWORD`, read from the firmware). This build does not send them,
so the Biscuit answers with an error.

### Wardriving (active)

`wardrive` (2.4 GHz according to the vendor; a dual-band device also reported
5 GHz) · `wardrive5g` (5 GHz) · `btwardrive` · `flockwardrive` ·
`btflockwardrive` (Bluetooth and Flock) · `wardriveall` (2.4 and 5 GHz,
Bluetooth, Flock and Meta).

The records carry no position: in the vendor's own set-up the phone app adds it.
A Biscuit driven from Home Assistant therefore lists what it hears, but not where.

### Bluetooth Scanning (default surface)

`sniffbt` (`type=…`) · `sniffbt_all` (no-argument preset, used by the device
button) · `sniffskim`.

The `sniffbt` key takes a required `type` from an allow-list (the single source
of truth is `catalogue.BT_SCAN_TYPES`):

- documented by the vendor: `all`, `airtag`, `flipper`, `flock`, `axon`,
  `meshtastic`;
- read from firmware v1.7.52, and not tried on a device yet: `findmy`,
  `samsung`, `meta`, `nyanbox`, `biscuit`, `ibeacon`. Firmware that does not know
  a type runs the general scan instead.

Run it either way:

```json
{"command":"run","key":"sniffbt","args":"type=airtag"}
```

or, in Home Assistant, with the dedicated `the_cookie_jar.start_bt_scan` action,
which offers the same list as a dropdown. Any other type is refused.

`flocksig` is the Flock IE-fingerprint scan (C5 firmware 1.5.8+, dual-radio
also WROOM 1.5.7+). All three arguments are mandatory:
`require_oui=<true|false>,band=<2.4|5|both>,full_sweep=<true|false>`.

### What Live results offers

The app's Live results asks what to listen for and picks the commands itself
([ADR-0035](architecture/decisions/0035-listen-for-several-things-in-turns.md)).
It uses `scan_ap`, `scan_all`, `sniff_beacon`, `sniff_probe`, `sniff_deauth`,
`sniff_pinescan`, `sniff_pwn`, `packetcount`, `sniffbt`, `sniffbt_all`,
`sniffskim`, `flockwardrive`, `flocksig`, `btflockwardrive` and `wardriveall`. It
leaves these out. Those that are not attacks can still be run under **Devices**,
except the five network scanners:

| Not offered | Why |
|---|---|
| Every attack | An attack is chosen on its own and confirmed each time, never ticked in a list |
| `sniff_pmkid`, `sniff_pmkid_channels` | They record handshakes |
| `packetmonitor` | It captures raw frames. What it sends is not documented, and the app does not read it |
| `channelanalyze` | It measures one channel. The documented command does not say which one, and the app does not read its record (`DATA:CHANACT:`) |
| `sniff_multissid` | It sends nothing over Bluetooth: it writes to the Biscuit's serial port only (read from the firmware for boards with one chip) |
| `scan_ping`, `scan_arp`, `scan_ports`, `scan_ssh`, `scan_telnet` | They need a network's name and password, which this build cannot send, and what they find is not read |
| `sniffbt` with `type=flock` | `flockwardrive` hears the same cameras. On a board with one radio chip it is the same scan |
| `scan_sta` | `scan_all` hears the same clients without a scan before it |
| `wardrive`, `wardrive5g`, `btwardrive` | The scans above hear the same |

`sniffesp`, which the firmware also takes, is not in the catalogue at all: in the
same image it starts nothing.

### Wi-Fi Attacks — GATED

| key | CMD | syntax |
|---|---|---|
| `atk_deauth_basic` | `attack` | `type=deauth,mode=basic,targets=BSSID,CH;...` |
| `atk_deauth_targeted` | `attack` | `type=deauth,mode=targeted,targets=STA,BSSID,CH;...` |
| `atk_deauth_manual` | `attack` | `type=deauth,mode=manual,targets=SRC,DST,CH;...` |
| `atk_deauth_sniff` | `attack` | `type=deauth,...,sniff=true` (`capture`) |
| `atk_beacon_random` | `attack` | `type=beacon,mode=random` |
| `atk_beacon_list` | `attack` | `type=beacon,mode=list,ssids=A;B;C` |
| `atk_beacon_aplist` | `attack` | `type=beacon,mode=aplist,ssids=A;B` |
| `atk_beacon_funny` | `attack` | `type=beacon,mode=funny` (built-in list) |
| `atk_rickroll` | `attack` | `type=rickroll` |
| `atk_probe` | `attack` | `type=probe,targets=SSID,BSSID,CH;...` |
| `atk_badmsg` | `attack` | `type=badmsg[,targeted=true],targets=STA,BSSID,CH,SSID;...` |
| `atk_sleep` | `attack` | `type=sleep[,targeted=true],targets=STA,BSSID,CH,SSID;...` |
| `sniff_pmkid_d` | `sniffpmkid` | `-d` (`capture`): sends deauthentication frames to obtain the PMKID |
| `sniff_pmkid_dl` | `sniffpmkid` | `-d -l` (`capture`): the same, only for the access points selected on the Biscuit (read from the firmware) |

**Changed:** `sniff_pmkid_d` and `sniff_pmkid_dl` were listed as ordinary scans.
They disconnect devices, so they are attacks now and need what every attack
needs: accepted terms, the master switch and `confirm`. Over MQTT they are
refused, as every attack is. An automation that runs one of them through the
integration has to add the confirmation:

```yaml
action: the_cookie_jar.run_command
data:
  device_id: <pick the Biscuit in the UI>
  key: sniff_pmkid_d
  confirm: sniff_pmkid_d
```

A target list carries at most 25 entries (the firmware maximum). A command
goes out as one Bluetooth write, so the app takes at most 480 characters of
arguments: fewer than 25 targets fit when each is long. `targeted=true`
on `atk_badmsg` / `atk_sleep` marks the targets explicitly; the default is a
broadcast to all provided stations.

### BLE Attacks — GATED

`atk_bt_apple` · `atk_bt_windows` · `atk_bt_samsung` · `atk_bt_google` ·
`atk_bt_flipper` · `atk_bt_all` · `atk_bt_airtag`. All `CMD:attack:type=bt_…`.

`atk_bt_airtag` needs one identifier, in firmware precedence order:
`payload=HEX` (the 22-byte public key captured from an AirTag scan, preferred),
`mac=XX:XX:XX:XX:XX:XX` (looks the payload up in the last-scan list), or
`target=N` (legacy last-scan index). At least one is required.

### Evil Portal — GATED (offensive) / *audit* (management)

| key | CMD | notes |
|---|---|---|
| `portal_list` | `portallist` | *audit* |
| `portal_start` | `portalstart ssid=…,bssid=…,channel=N,file=X.html,deauth=true/false` | **gated** |
| `portal_stop` | `portalstop` | *audit* (always allowed to halt) |
| `portal_creds` | `portalcreds` | **gated**, `capture` — captured credentials |
| `portal_clearcreds` | `portalclearcreds` | *audit* |
| `portal_remote` | `portalremote ssid=X,password=X` | **gated** |
| `portal_download` | `portaldownload ssid=X,password=X,file=X.html` | **gated** |
| `portal_delete` | `portaldelete file=X.html` | *audit* |
| `karma_start` | `karmastart ssid=X,file=X.html,channel=N` | **gated** |
| `karma_stop` | `karmastop` | *audit* (always allowed to halt) |

## Not yet exposed: firmware update (OTA)

The firmware's `CMD:ota:start3,<ssidB64>,<passwordB64>,<prod|beta>,<normal|force>`
family (and `CMD:ota:cancel:`) is **deliberately not in this catalogue**. It is
unlike every other command: positional comma-separated arguments rather than the
validated `name=value` grammar, Base64-encoded Wi-Fi credentials in the frame,
and a multi-stage install/verify/reconnect state machine with its own
`OTA:STATUS:` progress stream. Exposing it safely needs a dedicated
credential-handling path and progress UI, tracked as its own roadmap item rather
than forced through the `run_command` argument model. `fw_updateall`
(`updateall`, *audit*) remains for the node-wide update trigger.

## Response prefixes

From the firmware's own reference: `RSP:` (command response), `ACK:` (command
acknowledged), `DATA:` (data payload), `STATUS:` (status update), `WIFI:` (Wi-Fi
connection status), `ERROR:` (error), `BATTERY:` (battery info).

## Lawful use

The attack commands are offensive wireless capabilities. Use them **only on
equipment you own or are explicitly authorised in writing to test**. In the UK,
deauthentication/jamming can engage the Wireless Telegraphy Act 2006; running an
evil portal / karma to capture others' credentials, or capturing traffic you are
not authorised to, engages the Computer Misuse Act 1990 and the Investigatory
Powers Act 2016. The master switch, confirmation and audit log are controls to
keep use deliberate and accountable — they are not authorisation. See
`legal-compliance.md`.
