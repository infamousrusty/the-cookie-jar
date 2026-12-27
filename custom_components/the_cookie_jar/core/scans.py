"""What a Biscuit can be asked to listen for, and the fewest scans that hear it.

A Biscuit runs one scan at a time: a second one ends the first (firmware
v1.7.52, read from its code, on a board with one radio chip). Some of its scans
hear several things at once, such as ``scanall`` (networks and the clients on
them) or ``wardriveall`` (networks, Bluetooth devices and Flock cameras). So
what an operator ticks is worked out here into *turns*: the fewest scans that
hear all of it, to be run one after another.

* A scan that hears several things is used when that saves a turn, and for one of
  them alone when nothing else hears it. Of two ways that take as many turns, the
  one that hears less besides what was asked for is taken: networks alone never
  bring every Bluetooth device nearby.
* A topic says so when its scan fills the list with more. ``scanall`` hears the
  networks with the clients, and is used since ``scansta`` finds clients only on
  networks that a scan before it has found. On a board with one radio chip the
  scans for Flock cameras, Meta glasses and Axon cameras are ``wardriveall`` under
  another name (firmware v1.7.52, read from its code).
* No attack is here, nothing that records a handshake, and nothing that needs
  the Biscuit to join a network. Those stay commands of their own.

Whoever runs the scans checks them again: each is a catalogue key with its
arguments, planned by ``commands.plan`` like any other command.

Pure: no I/O, no clock, no state.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import chain, combinations

WIFI = "wifi"
BLUETOOTH = "bluetooth"
BOTH = "both"


@dataclass(frozen=True, slots=True)
class Topic:
    """Something to listen for, in the operator's words."""

    id: str
    radio: str  # WIFI, BLUETOOTH or BOTH
    title: str
    hint: str = ""


@dataclass(frozen=True, slots=True)
class Scan:
    """A catalogue command and the topics it hears."""

    key: str
    hears: tuple[str, ...]
    args: str = ""
    # What it finds is reported as any Bluetooth device is, with nothing to say
    # what it was found to be.
    unmarked: bool = False
    # Of such a scan that can report every other device too: the type in the
    # record of those that it looked for.
    device_type: str = ""


_AND_ALL = "Can list every network and Bluetooth device too"

TOPICS: tuple[Topic, ...] = (
    Topic("networks", WIFI, "Networks", "Access points, with channel and security"),
    Topic(
        "clients",
        WIFI,
        "Devices on a network",
        "Wi-Fi clients and the network each is on. Lists the networks too",
    ),
    Topic(
        "beacons",
        WIFI,
        "Networks, by every beacon",
        "Hears each network many times a second, hidden ones too",
    ),
    Topic(
        "probes",
        WIFI,
        "Devices looking for a network",
        "Probe requests, with the network names a device asks for",
    ),
    Topic(
        "disconnects",
        WIFI,
        "Disconnect frames",
        "Deauthentication: many of them are how such an attack looks",
    ),
    Topic("pineapple", WIFI, "Wi-Fi Pineapples", "Suspected rogue access points"),
    Topic("pwnagotchi", WIFI, "Pwnagotchis", "They collect handshakes, and say so"),
    Topic("frames", WIFI, "Frame counts", "How many frames of each kind are in the air"),
    Topic("bluetooth", BLUETOOTH, "All Bluetooth devices", "Low Energy and Classic"),
    Topic("trackers", BLUETOOTH, "Find My trackers", "AirTags and others on Apple's network"),
    Topic("airtag", BLUETOOTH, "AirTags only"),
    Topic("smarttag", BLUETOOTH, "Samsung SmartTags"),
    Topic("flipper", BLUETOOTH, "Flipper Zeros"),
    Topic(
        "skimmer", BLUETOOTH, "Card skimmers", "HC-05 and similar modules, also used by hobbyists"
    ),
    Topic("axon", BLUETOOTH, "Axon body cameras", _AND_ALL),
    Topic("meta", BLUETOOTH, "Meta and Ray-Ban glasses", _AND_ALL),
    Topic("meshtastic", BLUETOOTH, "Meshtastic radios"),
    Topic("ibeacon", BLUETOOTH, "iBeacons"),
    Topic("nyanbox", BLUETOOTH, "nyanBOX badges"),
    Topic("biscuit", BLUETOOTH, "Other Biscuits"),
    Topic("flock", BOTH, "Flock cameras", f"Number plate cameras. {_AND_ALL}"),
    Topic(
        "flocksig",
        BOTH,
        "Flock cameras, by fingerprint",
        "Experimental: by how they look for a network, at any distance",
    ),
)
TOPIC_IDS: frozenset[str] = frozenset(topic.id for topic in TOPICS)

# In the order the turns are taken.
SCANS: tuple[Scan, ...] = (
    Scan("scan_all", ("networks", "clients")),
    Scan("wardriveall", ("networks", "bluetooth", "flock", "meta")),
    Scan("btflockwardrive", ("bluetooth", "flock")),
    Scan("scan_ap", ("networks",)),
    Scan("sniff_beacon", ("beacons",)),
    Scan("sniff_probe", ("probes",)),
    Scan("sniff_deauth", ("disconnects",)),
    Scan("sniff_pinescan", ("pineapple",)),
    Scan("sniff_pwn", ("pwnagotchi",)),
    Scan("packetcount", ("frames",)),
    Scan("sniffbt_all", ("bluetooth",)),
    Scan("sniffbt", ("trackers", "airtag"), "type=findmy"),
    Scan("sniffbt", ("airtag",), "type=airtag", unmarked=True),
    Scan("sniffbt", ("smarttag",), "type=samsung", unmarked=True),
    Scan("sniffbt", ("flipper",), "type=flipper", unmarked=True),
    Scan("sniffskim", ("skimmer",), unmarked=True),
    Scan("sniffbt", ("axon",), "type=axon", unmarked=True, device_type="AXON"),
    Scan("sniffbt", ("meta",), "type=meta"),
    Scan("sniffbt", ("meshtastic",), "type=meshtastic", unmarked=True),
    Scan("sniffbt", ("ibeacon",), "type=ibeacon"),
    Scan("sniffbt", ("nyanbox",), "type=nyanbox"),
    Scan("sniffbt", ("biscuit",), "type=biscuit"),
    Scan("flockwardrive", ("flock",)),
    Scan("flocksig", ("flocksig",), "require_oui=true,band=both,full_sweep=false"),
)
_UNMARKED = {(scan.key, scan.args.removeprefix("type=")): scan for scan in SCANS if scan.unmarked}


def looked_for(key: str, scan_type: str, device_type: str) -> str:
    """The topic that a scan found a Bluetooth device for, when only the scan can tell.

    "" for a scan that says it in the record, or that looks for nothing in
    particular, and for a device that it reports besides.
    """
    scan = _UNMARKED.get((key, scan_type))
    if scan is None or scan.device_type not in ("", device_type):
        return ""
    return scan.hears[0]


def turns(topics: Iterable[str], menu: Sequence[Scan] = SCANS) -> tuple[Scan, ...]:
    """The fewest scans that hear all of ``topics``, in the order to run them.

    ``menu`` is what the device can run: a Biscuit's scans, unless it is another board.
    Raises ``ValueError`` when there is no topic, or one that nothing on the menu hears.
    """
    wanted = frozenset(topics)
    if not wanted or not wanted <= {topic for scan in menu for topic in scan.hears}:
        raise ValueError("unknown topic" if wanted else "no topic")
    several = [scan for scan in menu if len(scan.hears) > 1]
    single = {scan.hears[0]: scan for scan in menu if len(scan.hears) == 1}
    plans = []
    for some in chain.from_iterable(combinations(several, n) for n in range(len(several) + 1)):
        heard = {topic for scan in some for topic in scan.hears}
        left = wanted - heard
        if left <= single.keys():
            plans.append((*some, *(single[topic] for topic in left)))
    # Of two equally short plans, the one that hears less besides what was asked.
    best = min(plans, key=lambda plan: (len(plan), sum(len(scan.hears) for scan in plan)))
    return tuple(sorted(best, key=menu.index))
