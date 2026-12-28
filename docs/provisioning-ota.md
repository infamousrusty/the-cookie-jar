# Provisioning, OTA & fleet management

What is supported today is the app with a Biscuit, and an ordinary ESPHome Bluetooth proxy:
the [quick start](quickstart.md) has both. This page is about the rest, which nobody has
reported as working from beginning to end: the ESPHome listening node, and the bridge on a
machine of its own ([known limitations](known-limitations.md#other-ways-to-run-it)).

## 1. Node identity

Each node has a stable `node_id` (e.g. `node-01`) used as:

- the MQTT topic root (`biscuit/node-01/…`),
- the MQTT username and client-cert CN (`biscuit-node-01`),
- the ESPHome device name (Route 1).

Keep a simple inventory (id, board variant, MAC, cert serial, location, firmware
route). A CSV/markdown table in your ops repo is sufficient at this scale.

## 2. Route 1 — ESPHome node provisioning

1. Install ESPHome (HA add-on or CLI).
2. Copy `esphome/secrets.example.yaml` → `esphome/secrets.yaml` and fill in
   Wi-Fi, and a per-node `api_encryption_key` (`openssl rand -base64 32`), which also
   protects the updates over the air.
3. Copy `esphome/cookie-jar-node.yaml` per node, adjust `substitutions`
   (`node_id`, `friendly_name`, `chip`, `led_pin`, `gps_*_pin`). For a proxy it is
   `esphome/bluetooth-proxy-node.yaml`.
4. **The chip:** `esp32`, `esp32c5`, `esp32c6` or `esp32s3`. Every change checks that
   ESPHome takes both files for each of them (`scripts/check_esphome.sh`); none was
   compiled or run on a board for it. A plain ESP32 is the safe choice.
5. First flash over USB; subsequent updates over the air. A board that has a firmware with
   an OTA password (`ota: password:`, as these examples had until 1.0.0-alpha.10) gets this
   one over USB once.

### OTA (Route 1)

ESPHome native OTA is **authenticated and encrypted** (with the API's key), and
HA shows update availability per node. This is materially better than the stock
firmware's unsigned OTA — prefer it for any unit you can reflash.

## 3. Route 2 — bridge provisioning (stock firmware kept)

1. Wire a USB-UART tap to the WROOM→C5 line (read-only TX tap by default).
   **Pins are not in the firmware image** — take them from the board schematic
   or a logic-analyser capture. Do not guess from the binary.
2. Deploy the bridge:
   - **HAOS:** install the add-on from `addon/` and set its options in the
     add-on UI, including the masked MQTT password (see `addon/README.md`).
   - **Linux host/Pi:** `bridge/systemd/biscuit-bridge.service` + a venv.
   - **Container:** `bridge/Dockerfile`, which is built and not run by the checks.
3. Issue the node its MQTT credentials + client cert (see Mosquitto README).

### OTA / updates (Route 2)

- The **bridge** itself updates like any add-on/container (pull a new image).
- The **stock Biscuit firmware** updates through the vendor's own OTA. Note from
  the analysis: vendor OTA is integrity-only (SHA-256, no code signing) and a
  plaintext HTTP fallback URL is compiled in. If you ever proxy/trigger it,
  force HTTPS; never execute or flash vendor firmware from this project's tooling
  (vendor images are treated as untrusted data here).

## 4. Fleet operations

- **Add a node:** issue creds + cert, add an ACL block, set `node_id`, deploy.
  Discovery creates the HA entities automatically.
- **Remove a node:** revoke its cert, delete its MQTT user and ACL block, remove
  its retained discovery/status topics (publish empty retained payloads).
- **Rotate secrets:** rotate the `MAC_HASH_KEY` to break cross-session
  linkability; rotate node certs on a schedule; rotate a node's ESPHome key if the
  node is lost.
- **Monitoring:** the `Node link` binary_sensor (LWT-driven) flags a node that
  drops off; alert on it in HA.

## 5. Open items before field deployment

- Confirm UART pin-out and the command framing (gates Route 2 remote control).
- Run the ESPHome examples on a real board (Route 1).
- Decide GPS on/off per node for data minimisation (fixed-site nodes don't need
  continuous position).
