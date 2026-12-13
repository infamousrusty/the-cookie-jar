# Biscuit Recon Bridge — Home Assistant add-on

Wraps the `bridge/` package (BLE↔MQTT) as a Home Assistant OS add-on with an
ingress web UI for seeing, selecting and managing Biscuit devices.

## Build / install

The add-on image reuses the Python package from `../bridge`. Because a HA
add-on build context is this directory, stage the package in before building:

```bash
cd addon
mkdir -p rootfs
cp ../bridge/requirements.txt rootfs/requirements.txt
cp -r ../bridge/biscuit_bridge rootfs/biscuit_bridge
```

Then copy the whole `addon/` directory to `/addons/biscuit_bridge/` on HAOS
(Samba/SSH add-on), reload, and install it from Settings → Add-ons. (A CI step
or a Makefile target should automate the staging copy; kept explicit here.)

## Requirements on the host

- A working **Bluetooth adapter** (BLE). The add-on uses host D-Bus → BlueZ
  (`host_dbus: true`).
- The **Mosquitto** add-on (or another broker) reachable over TLS, with a
  per-node user and the fleet CA in `/ssl` (see `../homeassistant/mosquitto/`).

## Options

| Option | Meaning |
|---|---|
| `transport` | `ble` (default) or `uart` (optional passive tap) |
| `node_id` / `name` | node identity (topic root + HA device name) |
| `mqtt_host` / `mqtt_port` / `mqtt_username` | broker connection (TLS) |
| `mac_mode` | `raw` / `hashed` / `truncated` data-minimisation mode |
| `min_rssi` | RSSI floor (dBm) |
| `drop_randomised` | drop randomised (locally-administered) MACs |
| `ble_discover_interval` | seconds between device re-scans |

Secrets (MQTT password, MAC hash key) come from the add-on's protected options /
a referenced secret, never the repo. The web UI opens from the add-on's panel
(ingress) — no port is exposed to the network.
