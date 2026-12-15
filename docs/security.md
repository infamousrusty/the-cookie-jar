# Security design & threat model

Security-first, defence in depth. The guiding principle from the firmware
analysis: **treat every Biscuit node as an untrusted host** (no Secure Boot, no
flash encryption, unsigned OTA) and **do not use the ESP-NOW mesh's shared key
as a trust boundary**. The controller↔node trust boundary is the TLS broker /
encrypted API, with per-node credentials.

## 1. Assets

- Observation data (device MACs, RSSI, names, GPS) — personal data; confidential.
- The controller (HAOS) and its automations.
- Node credentials (MQTT creds, TLS keys, API/OTA keys).
- The command path (prevent unauthorised control of nodes).

## 2. Trust boundaries

| Boundary | Control |
|---|---|
| Node ↔ broker | MQTT over **TLS 1.2+**, per-node username + **mutual TLS** (client cert), per-node **ACL** limiting each node to `biscuit/<its id>/#` |
| ESPHome node ↔ HA | Encrypted **native API** (per-node PSK) + authenticated OTA |
| Node internals (add-on ↔ stock host) | Add-on **holds its own keys**; does not inherit trust from host firmware |
| ESP-NOW mesh | **Out of the trust boundary.** Shared static PSK (`BiscuitNode2026`, inferred) is assumed compromised; never used to authenticate anything that matters |

## 3. Controls (implemented in this repo)

- **No anonymous MQTT, no plaintext 1883 exposed** — `homeassistant/mosquitto/mosquitto.conf`.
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
- **Command allow-list, documented grammar only** — the bridge emits only the
  Biscuit's documented `CMD:` commands; unknown or undocumented/offensive
  commands (deauth, spoof, wardrive, …) are rejected, never translated to a
  frame (`bridge/biscuit_bridge/commands.py`, `docs/biscuit-ble-protocol.md`).
- **BLE control constraints** — the Biscuit's GATT link is unauthenticated/
  unencrypted until bonded, and only one central may connect at a time. Treat
  BLE as a local, physical-proximity control plane: site the node where only
  trusted parties are in BLE range, don't expose its control over the air, and
  keep the authenticated trust boundary at the MQTT/TLS broker between the node
  host and HA.
- **Untrusted input handling** — advertised device names are treated as hostile:
  the parser never raises, bounds memory on a desynced stream, and names are
  slugified before use in any topic/id (`parser.py`, `mqtt_publisher.slugify`).
- **Non-root, hardened runtime** — container runs as uid 10001; the systemd unit
  uses `ProtectSystem=strict`, dropped capabilities, and a device allow-list.
- **Authenticated, integrity-checked OTA** for ESPHome nodes (native OTA with
  password), unlike the stock firmware's unsigned OTA.

## 4. Residual risks & mitigations

| Risk | Mitigation / note |
|---|---|
| Stock host firmware is unsigned/unencrypted | Keep add-on secrets on the add-on, not host NVS; don't trust host-reported state for security decisions |
| ESP-NOW mesh join/spoof via shared PSK | Don't rely on the mesh; if mesh participation is ever needed, treat all mesh data as unauthenticated |
| Lost/stolen field node exposes its cert | Per-node certs + revocation; scope each node's ACL so one node's compromise can't read the fleet |
| MAC hash brute-force (≈2^48 space) | Keyed hash with a secret per-deployment key; rotate to break linkability; prefer `truncated` where counting suffices |
| Observation data at rest | Short `recorder` retention + nightly purge; consider disk encryption on the HAOS host |

## 5. Hardening checklist (deployment)

- [ ] Private CA generated; `ca.key` kept offline.
- [ ] Per-node client certs issued; mutual TLS enabled (`require_certificate true`).
- [ ] ACL file applied and tested (node-01 cannot touch node-02's topics).
- [ ] `MQTT_PASSWORD` and `MAC_HASH_KEY` supplied via env/secret, not in the repo.
- [ ] ESPHome `api` encryption key and `ota` password set per node in `secrets.yaml`.
- [ ] `recorder.purge_keep_days` set to your lawful retention period.
- [ ] HAOS host on a trusted network segment / VLAN; broker not exposed to WAN.
- [ ] Node sited so only trusted parties are within BLE range of its control plane.
