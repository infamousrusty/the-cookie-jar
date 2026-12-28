# Provisioning, OTA & fleet management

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
   Wi-Fi, a per-node `api_encryption_key` (`openssl rand -base64 32`) and an
   `ota_password` (`openssl rand -hex 24`).
3. Copy `esphome/cookie-jar-node.yaml` per node, adjust `substitutions`
   (`node_id`, `friendly_name`, `led_pin`, `gps_*_pin`) and the `esp32.board`.
4. **Confirm chip support** — ESP32-C5 support in ESPHome is still maturing;
   classic ESP32 (WROOM) is fully supported. Verify against your ESPHome release
   before flashing a C5.
5. First flash over USB; subsequent updates over the air.

### OTA (Route 1)

ESPHome native OTA is **authenticated** (password) and integrity-checked, and
HA shows update availability per node. This is materially better than the stock
firmware's unsigned OTA — prefer it for any unit you can reflash.

A board that is only for testing radios takes the
[development image](development-image.md) instead.

## 3. Route 2 — bridge provisioning (stock firmware kept)

1. Wire a USB-UART tap to the WROOM→C5 line (read-only TX tap by default).
   **Pins are not in the firmware image** — take them from the board schematic
   or a logic-analyser capture. Do not guess from the binary.
2. Deploy the bridge:
   - **HAOS:** install the add-on from `addon/` and set its options in the
     add-on UI, including the masked MQTT password (see `addon/README.md`).
   - **Linux host/Pi:** `bridge/systemd/biscuit-bridge.service` + a venv.
   - **Container:** `bridge/Dockerfile`.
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
  linkability; rotate node certs on a schedule; rotate ESPHome OTA/API keys if a
  node is lost.
- **Monitoring:** the `Node link` binary_sensor (LWT-driven) flags a node that
  drops off; alert on it in HA.

## 5. Open items before field deployment

- Confirm UART pin-out and the command framing (gates Route 2 remote control).
- Confirm ESPHome ESP32-C5 support if using C5 boards for Route 1.
- Decide GPS on/off per node for data minimisation (fixed-site nodes don't need
  continuous position).
