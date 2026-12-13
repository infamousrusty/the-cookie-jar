"""Constants for the Biscuit Recon integration."""

DOMAIN = "biscuit_recon"

# Documented Biscuit BLE GATT surface (see docs/biscuit-ble-protocol.md).
SERVICE_UUID = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
CMD_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a8"
RSP_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a9"
STATUS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26aa"
SETTINGS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26ab"

# Config/option keys
CONF_ADDRESS = "address"
OPT_ATTACKS_ENABLED = "attacks_enabled"
OPT_MAC_MODE = "mac_mode"
OPT_MIN_RSSI = "min_rssi"

DEFAULT_MIN_RSSI = -95
AUDIT_LOG_FILENAME = "biscuit-audit.log"
