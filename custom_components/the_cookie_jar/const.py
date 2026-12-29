"""Constants for The Cookie Jar's Home Assistant integration."""

DOMAIN = "the_cookie_jar"
# This integration's earlier domain (legacy.py, ADR-0034).
LEGACY_DOMAIN = "biscuit_recon"

# Documented Biscuit BLE GATT surface (see docs/biscuit-ble-protocol.md).
SERVICE_UUID = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
CMD_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a8"
RSP_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26a9"
STATUS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26aa"
SETTINGS_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26ab"
# Optional encrypted-link setup/verification (LE Secure Connections, Just Works).
# Reading it is the only pairing trigger; absent on older firmware.
SECURITY_CHAR = "beb5483e-36e1-4688-b7f5-ea07361b26ac"

# Standard Bluetooth Device Information Service characteristics, tried as
# fallback sources during claim-based onboarding.
DIS_SERIAL_CHAR = "00002a25-0000-1000-8000-00805f9b34fb"  # Serial Number String
DIS_FIRMWARE_CHAR = "00002a26-0000-1000-8000-00805f9b34fb"  # Firmware Revision String
DIS_SOFTWARE_CHAR = "00002a28-0000-1000-8000-00805f9b34fb"  # Software Revision String

# Config-entry data keys captured/verified at onboarding.
CONF_SERIAL = "serial"
CONF_FIRMWARE = "firmware"
CONF_CLAIM_BY_MAC = "claim_by_mac"
# Per-entry secret for the hashed MAC mode (hex). Created at set-up, never shown.
CONF_MAC_HASH_KEY = "mac_hash_key"

# Config/option keys
CONF_ADDRESS = "address"
# Instead of an address, and then the unique id of an entry without a Biscuit: it
# loads the integration for the boards that the app reaches through it (ADR-0070).
ONLY_BOARDS = "boards"
OPT_ATTACKS_ENABLED = "attacks_enabled"
OPT_MAC_MODE = "mac_mode"
OPT_MIN_RSSI = "min_rssi"
OPT_REGION = "region"
OPT_KEEP_CONNECTED = "keep_connected"

DEFAULT_MIN_RSSI = -95
AUDIT_LOG_FILENAME = "biscuit-audit.log"

# First-run legal interlock: immutable, tamper-evident acceptance ledger.
ACCEPTANCE_LOG_FILENAME = "biscuit-acceptance.jsonl"

# For how long a Biscuit whose link was lost still counts as there: the link is
# usually back by then.
AVAILABLE_AFTER_LOSS_SECONDS = 45
# For how long a release leaves the Biscuit to somebody else.
RELEASE_SECONDS = 600

# Entity state is written at most once per this many seconds while notifications
# stream in (the first update is immediate, the rest are merged).
UPDATE_COOLDOWN_SECONDS = 1.0

# A line that cannot be processed is counted every time but logged at most once
# per this many seconds.
LINE_ERROR_LOG_INTERVAL_SECONDS = 60.0
