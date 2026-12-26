"""What a Biscuit can be asked to listen for, and the fewest scans that hear it.

A Biscuit runs one scan at a time: a second one ends the first (firmware
v1.7.52, read from its code, on a board with one radio chip). Some of its scans
hear several things at once, such as ``scanall`` (networks and the clients on
them) or ``wardriveall`` (networks, Bluetooth devices and Flock cameras). So
what an operator ticks is worked out here into *turns*: the fewest scans that
hear all of it, to be run one after another.

* A scan that hears several things is used when everything it would fill the
  list with was asked for. That it also finds a rare thing, such as a Flock
  camera, is no reason against it. ``scanall`` is used for clients alone too, and
  the topic says that the networks come with them: ``scansta`` finds clients only
  on networks that a scan before it has found.
* No attack is here, nothing that records a handshake, and nothing that needs
  the Biscuit to join a network. Those stay commands of their own.

Whoever runs the scans checks them again: each is a catalogue key with its
arguments, planned by ``commands.plan`` like any other command.

Pure: no I/O, no clock, no state.
"""

from __future__ import annotations

from collections.abc import Iterable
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
    # The topics that must be asked for before a scan of several is used: those
    # that fill the list. Empty for a scan of one topic, which is all it needs.
    needs: tuple[str, ...] = ()
    # What it finds is reported as any Bluetooth device is, with nothing to say
    # what it was found to be.
    unmarked: bool = False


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
    Topic("axon", BLUETOOTH, "Axon body cameras"),
    Topic("meta", BLUETOOTH, "Meta and Ray-Ban glasses"),
    Topic("meshtastic", BLUETOOTH, "Meshtastic radios"),
    Topic("ibeacon", BLUETOOTH, "iBeacons"),
    Topic("nyanbox", BLUETOOTH, "nyanBOX badges"),
    Topic("biscuit", BLUETOOTH, "Other Biscuits"),
    Topic("flock", BOTH, "Flock cameras", "Number plate cameras, over Wi-Fi and Bluetooth"),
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
    Scan("scan_all", ("networks", "clients"), needs=("clients",)),
    Scan(
        "wardriveall",
        ("networks", "bluetooth", "flock", "meta"),
        needs=("networks", "bluetooth"),
    ),
    Scan("btflockwardrive", ("bluetooth", "flock"), needs=("bluetooth", "flock")),
    Scan("scan_ap", ("networks",)),
    Scan("sniff_beacon", ("beacons",)),
    Scan("sniff_probe", ("probes",)),
    Scan("sniff_deauth", ("disconnects",)),
    Scan("sniff_pinescan", ("pineapple",)),
    Scan("sniff_pwn", ("pwnagotchi",)),
    Scan("packetcount", ("frames",)),
    Scan("sniffbt_all", ("bluetooth",)),
    Scan("sniffbt", ("trackers", "airtag"), "type=findmy", needs=("trackers",)),
    Scan("sniffbt", ("airtag",), "type=airtag", unmarked=True),
    Scan("sniffbt", ("smarttag",), "type=samsung", unmarked=True),
    Scan("sniffbt", ("flipper",), "type=flipper", unmarked=True),
    Scan("sniffskim", ("skimmer",), unmarked=True),
    Scan("sniffbt", ("axon",), "type=axon", unmarked=True),
    Scan("sniffbt", ("meta",), "type=meta"),
    Scan("sniffbt", ("meshtastic",), "type=meshtastic", unmarked=True),
    Scan("sniffbt", ("ibeacon",), "type=ibeacon"),
    Scan("sniffbt", ("nyanbox",), "type=nyanbox"),
    Scan("sniffbt", ("biscuit",), "type=biscuit"),
    Scan("flockwardrive", ("flock",)),
    Scan("flocksig", ("flocksig",), "require_oui=true,band=both,full_sweep=false"),
)
_SEVERAL = tuple(scan for scan in SCANS if len(scan.hears) > 1)
_SINGLE = {scan.hears[0]: scan for scan in SCANS if len(scan.hears) == 1}
_UNMARKED = {
    (scan.key, scan.args.removeprefix("type=")): scan.hears[0] for scan in SCANS if scan.unmarked
}


def looked_for(key: str, scan_type: str) -> str:
    """The topic of a scan whose finds are reported as any Bluetooth device is; "" for others."""
    return _UNMARKED.get((key, scan_type), "")


def turns(topics: Iterable[str]) -> tuple[Scan, ...]:
    """The fewest scans that hear all of ``topics``, in the order to run them.

    Raises ``ValueError`` when there is no topic, or one that is not known.
    """
    wanted = frozenset(topics)
    if not wanted or not wanted <= TOPIC_IDS:
        raise ValueError("unknown topic" if wanted else "no topic")
    usable = [scan for scan in _SEVERAL if wanted.issuperset(scan.needs)]
    plans = []
    for some in chain.from_iterable(combinations(usable, n) for n in range(len(usable) + 1)):
        heard = {topic for scan in some for topic in scan.hears}
        left = wanted - heard
        if left <= _SINGLE.keys():
            plans.append((*some, *(_SINGLE[topic] for topic in left)))
    # Of two equally short plans, the one that hears less besides what was asked.
    best = min(plans, key=lambda plan: (len(plan), sum(len(scan.hears) for scan in plan)))
    return tuple(sorted(best, key=SCANS.index))
