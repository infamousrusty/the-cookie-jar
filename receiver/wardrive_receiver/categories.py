"""Ten groups for everything that is heard, whatever heard it.

The index has a technology and a category for each observation, and there are many
categories: each firmware, app and decoder has its own words. A person who looks for cameras
wants all cameras. So each category belongs to one group here, and pages, device records and
Home Assistant work with the groups.

A group says what something would be if the category is right. How far to believe that is
another question, and :func:`level` answers it from the confidence of the classification and
from what a person has said.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

NETWORKS = "networks"
PERSONAL = "personal"
TRACKERS = "trackers"
CAMERAS = "cameras"
AIR_AND_SEA = "air_and_sea"
HOME = "home"
MESH = "mesh"
TOOLS = "tools"
TROUBLE = "trouble"
UNKNOWN = "unknown"

#: In the order in which they are listed, what matters first.
GROUPS: Mapping[str, str] = MappingProxyType(
    {
        TRACKERS: "Trackers",
        CAMERAS: "Cameras and surveillance",
        TOOLS: "Security tools",
        TROUBLE: "Radio trouble",
        AIR_AND_SEA: "Aircraft, drones and ships",
        MESH: "Mesh and amateur radio",
        HOME: "Smart home and sensors",
        PERSONAL: "Bluetooth devices",
        NETWORKS: "Networks",
        UNKNOWN: "Unknown",
    }
)

_IN_GROUPS: dict[str, str] = {
    NETWORKS: "WIFI_ACCESS_POINT CELLULAR_CELL SATELLITE_NTN AMAZON_SIDEWALK",
    PERSONAL: "BLE_DEVICE IBEACON BLUETOOTH_BEACON META_SMART_GLASSES SMART_GLASSES",
    TRACKERS: (
        "AIRTAG FMNA_TRACKER DULT_TRACKER SMARTTAG TILE_TRACKER GENERIC_BLE_TRACKER "
        "TRACKING_DEVICE RETAIL_TRACKER ULTRASONIC_BEACON"
    ),
    CAMERAS: (
        "FLOCK FLOCK_SIGNATURE AXON BODY_CAMERA CCTV_CAMERA HIDDEN_CAMERA PTZ_CAMERA "
        "RED_LIGHT_CAMERA SPEED_CAMERA THERMAL_CAMERA NIGHT_VISION RAVEN_GUNSHOT_DETECTOR "
        "SHOTSPOTTER FACIAL_RECOGNITION CLEARVIEW_AI CROWD_ANALYTICS PALANTIR_DEVICE "
        "PENGUIN_SURVEILLANCE PIGVISION_SYSTEM L3HARRIS_SURVEILLANCE MOTOROLA_POLICE_TECH "
        "POLICE_RADIO POLICE_VEHICLE FLEET_VEHICLE SURVEILLANCE_INFRASTRUCTURE "
        "SURVEILLANCE_VAN UNKNOWN_SURVEILLANCE HIDDEN_TRANSMITTER TOLL_READER TRAFFIC_SENSOR "
        "CELLEBRITE_FORENSICS GRAYKEY_DEVICE STINGRAY_IMSI ARLO_CAMERA BLINK_CAMERA "
        "EUFY_CAMERA NEST_CAMERA WYZE_CAMERA RING_DOORBELL"
    ),
    AIR_AND_SEA: "ADS_B ADS_B_TRANSPONDER DRONE_REMOTE_ID SURVEILLANCE_AIRCRAFT SHIP",
    HOME: (
        "ZIGBEE_DEVICE THREAD_DEVICE ISM_SENSOR VEHICLE_TPMS ADT_DEVICE SIMPLISAFE_DEVICE "
        "VIVINT_DEVICE"
    ),
    MESH: "MESHTASTIC LORA_DEVICE AMATEUR_STATION",
    TOOLS: (
        "BISCUIT NYANBOX PWNAGOTCHI FLIPPER_ZERO WIFI_PINEAPPLE SKIMMER_SUSPECT BASH_BUNNY "
        "GENERIC_HACKING_TOOL HACKRF_SDR KEYCROC LAN_TURTLE PACKET_SNIFFER PROXMARK SCREEN_CRAB "
        "SHARK_JACK USB_RUBBER_DUCKY"
    ),
    TROUBLE: (
        "DISCONNECT_FRAMES FLIPPER_ZERO_SPAM GNSS_JAMMER GNSS_SPOOFER GNSS_ANOMALY RF_JAMMER "
        "RF_INTERFERENCE RF_ANOMALY WIFI_ANOMALY CELLULAR_ANOMALY SATELLITE_ANOMALY "
        "ULTRASONIC_ANOMALY ULTRASONIC_JAMMER ROGUE_AP MAN_IN_MIDDLE"
    ),
}

#: The group of each category that is known by name.
GROUP_OF: Mapping[str, str] = MappingProxyType(
    {name: group for group, names in _IN_GROUPS.items() for name in names.split()}
)

#: What something is called by its radio alone, and what is no name at all.
BY_RADIO = frozenset(
    {
        "WIFI_ACCESS_POINT",
        "BLE_DEVICE",
        "CELLULAR_CELL",
        "ZIGBEE_DEVICE",
        "THREAD_DEVICE",
        "LORA_DEVICE",
        "ADS_B_TRANSPONDER",
        "ISM_SENSOR",
        "SHIP",
        "AMATEUR_STATION",
        "OTHER",
        "UNCLASSIFIED",
    }
)


def group_of(category: str) -> str:
    """The group of a category. What a radio is heard as has one too, such as an access point."""
    return GROUP_OF.get(category, UNKNOWN)


def count_groups(categories: Mapping[str, int]) -> dict[str, int]:
    """How many are in each group, of so many in each category."""
    counts = dict.fromkeys(GROUPS, 0)
    for category, count in categories.items():
        counts[group_of(category)] += count
    return {group: count for group, count in counts.items() if count}


LEVELS = ("weak", "moderate", "strong", "confirmed")


def level(confidence: float, review: str = "") -> str:
    """How far to believe a category. Only a person confirms one."""
    if review == "confirmed":
        return "confirmed"
    return "strong" if confidence >= 0.85 else "moderate" if confidence >= 0.6 else "weak"
