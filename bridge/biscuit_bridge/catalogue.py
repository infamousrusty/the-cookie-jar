"""The documented Biscuit command catalogue, by category.

This is the command set copied from the Biscuit firmware's Terminal Commands
reference (supplied by the device owner) plus the BLE-confirmed core. Each entry
records how a command is sent over the documented BLE grammar
(``CMD:<command>:[params]``) and how this bridge must *handle* it.

The class of an entry (``kind``) decides who may use it (ADR-0036); an entry
without one does not load:
  * ``PASSIVE``  — listens, or ends a scan. A Bluetooth scan sends scan requests
    as well, as a phone does when it searches, and nothing else.
  * ``ACTIVE``   — transmits or probes to do its work. Audit-logged.
  * ``MANAGING`` — changes the Biscuit or what it has stored, or ends an attack.
    Audit-logged.
  * ``ATTACK``   — an offensive capability. MUST be master-enabled, requires an
    explicit per-invocation confirmation, and every invocation is audit-logged.
    These are OFF the default surface.

Two flags say what a command does, whatever its class:
  * ``capture`` — captures credential/handshake material (PMKID/EAPOL): audit-
    logged, and never for everyone. Carries data-protection / interception-law
    weight (see docs/legal-compliance.md).
  * ``active``  — transmits/probes rather than passively listening.

Argument syntax and validation
-------------------------------
A command's *identity* parameters (``fixed_params`` — e.g. ``type=deauth``,
``mode=basic``) are baked in and an operator can never change them, so no
argument can morph one command into another (a scan into an attack, one attack
into a different one). The parameters an operator *may* supply are declared
explicitly in ``params`` as an allow-list, each with its own value rule
(``ParamKind``). ``commands.plan`` rejects any parameter not on that list and
any value that fails its rule, and only then composes the BLE frame — nothing
an operator types is concatenated into the frame unvalidated.

Nothing here performs an attack; it describes command strings the owner's device
already accepts. The offensive capability lives in the vendor firmware. See
docs/command-catalogue.md for the full reference and the lawful-use rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ParamKind(Enum):
    """The value rule a declared operator parameter is validated against."""

    ENUM = "enum"  # one of ``allowed``
    BOOL = "bool"  # true | false
    MAC = "mac"  # a single BLE/Wi-Fi MAC, AA:BB:CC:DD:EE:FF
    CHANNEL = "channel"  # a single Wi-Fi channel, 1..196
    CHANNELS = "channels"  # comma list of channels, e.g. 1,6,11
    HEX = "hex"  # even-length hex payload
    FILE = "file"  # a bare filename (no path separators, no traversal)
    SSID = "ssid"  # a single SSID (printable, no frame delimiters)
    SSIDS = "ssids"  # semicolon list of SSIDs, e.g. A;B;C
    CREDENTIAL = "credential"  # a password/token (printable, no frame delimiters)
    TARGETS = "targets"  # semicolon list of comma-separated target records
    INDEX = "index"  # a small non-negative list index (0..255)


class CommandClass(Enum):
    """What a command is, for the question who may use it (ADR-0036)."""

    PASSIVE = "passive"
    ACTIVE = "active"
    MANAGING = "managing"
    ATTACK = "attack"


PASSIVE, ACTIVE, MANAGING, ATTACK = CommandClass


@dataclass(frozen=True)
class ParamSpec:
    """One parameter an operator may supply to a command.

    ``name`` is the key as it appears in the BLE param string (``name=value``).
    ``allowed`` is the value allow-list for ``ParamKind.ENUM``.
    """

    name: str
    kind: ParamKind
    required: bool = False
    allowed: frozenset[str] | None = None


# Single source of truth for the documented Bluetooth scan targets. Used by the
# parameterised ``sniffbt`` catalogue entry and by the ``start_bt_scan`` device
# command so the two paths never drift. The second row is read from firmware
# v1.7.52: the vendor's feature pages describe findmy, meta, nyanbox and biscuit
# without the command, and samsung and ibeacon not at all. Firmware that does not
# know a type runs the general scan instead.
BT_SCAN_TYPES: frozenset[str] = frozenset(
    {"all", "airtag", "flipper", "flock", "axon", "meshtastic"}
    | {"findmy", "samsung", "meta", "nyanbox", "biscuit", "ibeacon"}
)
# Documented Wi-Fi scan modes exposed on the ``start_wifi_scan`` device command.
WIFI_SCAN_MODES: dict[str, str] = {"ap": "scanap", "sta": "scansta", "all": "scanall"}
# Bands accepted by the Flock IE-fingerprint scan (``flocksig``).
FLOCKSIG_BANDS: frozenset[str] = frozenset({"2.4", "5", "both"})
# Base command tokens that always halt activity — allowed without a confirm so an
# operator can always stop, even with attacks disabled.
STOP_COMMANDS = frozenset({"stopscan", "portalstop", "karmastop"})
# The firmware caps a deauth/attack target list at 25 entries.
MAX_TARGETS = 25


@dataclass(frozen=True)
class CommandSpec:
    key: str  # unique id used by the "run" command
    command: str  # base token sent as CMD:<command>:<params>
    category: str
    summary: str
    kind: CommandClass  # who may use it (ADR-0036); no default on purpose
    fixed_params: str = ""  # immutable identity params (e.g. "type=deauth,mode=basic")
    params: tuple[ParamSpec, ...] = ()  # operator-settable params (allow-list)
    one_of: tuple[str, ...] = ()  # at least one of these params must be supplied
    active: bool = False  # transmits/probes (not passive)
    capture: bool = False  # captures credential/handshake material
    # What it changes on the Biscuit for good, in words. The interface asks before it
    # sends one of these, as it does before an attack.
    permanent: str = ""

    @property
    def requires_args(self) -> bool:
        """True if the operator must supply at least one required parameter."""
        return any(p.required for p in self.params)

    @property
    def attack(self) -> bool:
        """An offensive capability: behind the three interlocks (ADR-0005)."""
        return self.kind is ATTACK

    @property
    def stops(self) -> bool:
        """It ends what the Biscuit is doing. Nobody who may reach it is ever refused that."""
        return self.command in STOP_COMMANDS

    @property
    def for_everyone(self) -> bool:
        """Whether it needs no administrator, and may come over MQTT (ADR-0036)."""
        return self.stops or (self.kind is PASSIVE and not self.capture)

    @property
    def audited(self) -> bool:
        return self.kind is not PASSIVE or self.capture


def _c(
    key: str, command: str, category: str, summary: str, kind: CommandClass, **more
) -> CommandSpec:
    return CommandSpec(key, command, category, summary, kind, **more)


def _p(name: str, kind: ParamKind, required: bool = False, allowed=None) -> ParamSpec:
    return ParamSpec(
        name=name,
        kind=kind,
        required=required,
        allowed=frozenset(allowed) if allowed is not None else None,
    )


CATALOGUE: list[CommandSpec] = [
    # -- Bulk Firmware ----------------------------------------------------
    _c(
        "fw_updateall",
        "updateall",
        "Bulk Firmware",
        "Update firmware on all nodes",
        MANAGING,
        permanent="Every node of this Biscuit installs other firmware",
        active=True,
    ),
    # -- Device management ------------------------------------------------
    # Clears every phone bond stored on the Biscuit, then disconnects. Logged.
    _c(
        "bond_clearall",
        "bondclearall",
        "Device management",
        "Reset saved phone bonds",
        MANAGING,
        permanent="Every phone paired with this Biscuit has to be paired again",
    ),
    # -- Wi-Fi Scanning (default surface) --------------------------------
    _c("scan_ap", "scanap", "Wi-Fi Scanning", "Wi-Fi AP scan (2.4/5 GHz)", PASSIVE),
    _c("scan_sta", "scansta", "Wi-Fi Scanning", "Wi-Fi station scan", PASSIVE),
    _c("scan_all", "scanall", "Wi-Fi Scanning", "Wi-Fi APs + stations", PASSIVE),
    _c("sniff_beacon", "sniffbeacon", "Wi-Fi Scanning", "Sniff beacons", PASSIVE),
    _c("sniff_probe", "sniffprobe", "Wi-Fi Scanning", "Sniff probe requests", PASSIVE),
    _c("sniff_deauth", "sniffdeauth", "Wi-Fi Scanning", "Sniff deauth frames", PASSIVE),
    # Hears what a Pwnagotchi announces of itself; it captures no handshake.
    _c("sniff_pwn", "sniffpwn", "Wi-Fi Scanning", "Pwnagotchi detection", PASSIVE),
    _c("sniff_pinescan", "sniffpinescan", "Wi-Fi Scanning", "Pineapple detection", PASSIVE),
    _c("sniff_multissid", "sniffmultissid", "Wi-Fi Scanning", "Multi-SSID AP detection", PASSIVE),
    _c("sniff_pmkid", "sniffpmkid", "Wi-Fi Scanning", "PMKID capture", PASSIVE, capture=True),
    # These two send deauthentication frames to make devices reconnect: an
    # attack on whoever is in range, whatever else they record.
    _c(
        "sniff_pmkid_d",
        "sniffpmkid",
        "Wi-Fi Attacks",
        "PMKID capture (deauth)",
        ATTACK,
        fixed_params="-d",
        capture=True,
        active=True,
    ),
    _c(
        "sniff_pmkid_dl",
        "sniffpmkid",
        "Wi-Fi Attacks",
        "PMKID capture (deauth, selected networks)",
        ATTACK,
        fixed_params="-d -l",
        capture=True,
        active=True,
    ),
    _c(
        "sniff_pmkid_channels",
        "sniffpmkid",
        "Wi-Fi Scanning",
        "PMKID capture on channels",
        PASSIVE,
        params=(_p("channels", ParamKind.CHANNELS, required=True),),
        capture=True,
    ),
    _c("packetmonitor", "packetmonitor", "Wi-Fi Scanning", "Packet monitor", PASSIVE, capture=True),
    # Counts frames by kind (DATA:STATS) and records none of them.
    _c("packetcount", "packetcount", "Wi-Fi Scanning", "Packet statistics", PASSIVE),
    _c("channelanalyze", "channelanalyze", "Wi-Fi Scanning", "Channel analyser", PASSIVE),
    _c("stopscan", "stopscan", "Wi-Fi Scanning", "Stop current scan", PASSIVE),
    _c("stopscan_f", "stopscan", "Wi-Fi Scanning", "Force stop scan", PASSIVE, fixed_params="-f"),
    # -- Wi-Fi Scanners (active) -----------------------------------------
    _c("scan_ping", "scanping", "Wi-Fi Scanners", "Ping sweep", ACTIVE, active=True),
    _c("scan_arp", "scanarp", "Wi-Fi Scanners", "ARP scan", ACTIVE, active=True),
    _c("scan_ports", "scanports", "Wi-Fi Scanners", "Port scan", ACTIVE, active=True),
    _c("scan_ssh", "scanssh", "Wi-Fi Scanners", "SSH service scan", ACTIVE, active=True),
    _c("scan_telnet", "scantelnet", "Wi-Fi Scanners", "Telnet service scan", ACTIVE, active=True),
    # -- Wardriving (active; the records carry no position) --------------
    _c("wardrive", "wardrive", "Wardriving", "Wi-Fi wardrive", ACTIVE, active=True),
    _c(
        "wardrive5g", "wardrive5g", "Wardriving", "Wi-Fi wardrive (5 GHz only)", ACTIVE, active=True
    ),
    _c("btwardrive", "btwardrive", "Wardriving", "Bluetooth wardrive", ACTIVE, active=True),
    _c(
        "flockwardrive", "flockwardrive", "Wardriving", "Flock-camera wardrive", ACTIVE, active=True
    ),
    _c(
        "btflockwardrive", "btflockwardrive", "Wardriving", "BT Flock wardrive", ACTIVE, active=True
    ),
    _c("wardriveall", "wardriveall", "Wardriving", "Combined wardrive", ACTIVE, active=True),
    # -- Bluetooth Scanning (default surface) ----------------------------
    # Parameterised scan: sniffbt type=<one of BT_SCAN_TYPES>.
    _c(
        "sniffbt",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan by type",
        PASSIVE,
        params=(_p("type", ParamKind.ENUM, required=True, allowed=BT_SCAN_TYPES),),
    ),
    # No-argument preset (the device-page button and quick runs use this).
    _c(
        "sniffbt_all",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan (all)",
        PASSIVE,
        fixed_params="type=all",
    ),
    _c("sniffskim", "sniffskim", "Bluetooth Scanning", "Skimmer detection", PASSIVE),
    # Flock IE-fingerprint scan (C5 1.5.8+; dual-radio also WROOM 1.5.7+). All
    # three arguments are mandatory per the firmware reference.
    _c(
        "flocksig",
        "flocksig",
        "Bluetooth Scanning",
        "Flock IE-fingerprint scan",
        PASSIVE,
        params=(
            _p("require_oui", ParamKind.BOOL, required=True),
            _p("band", ParamKind.ENUM, required=True, allowed=FLOCKSIG_BANDS),
            _p("full_sweep", ParamKind.BOOL, required=True),
        ),
    ),
    # -- Wi-Fi Attacks (GATED) -------------------------------------------
    _c(
        "atk_deauth_basic",
        "attack",
        "Wi-Fi Attacks",
        "Deauth by AP",
        ATTACK,
        fixed_params="type=deauth,mode=basic",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        active=True,
    ),
    _c(
        "atk_deauth_targeted",
        "attack",
        "Wi-Fi Attacks",
        "Deauth specific stations",
        ATTACK,
        fixed_params="type=deauth,mode=targeted",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        active=True,
    ),
    _c(
        "atk_deauth_sniff",
        "attack",
        "Wi-Fi Attacks",
        "Deauth + EAPOL capture",
        ATTACK,
        fixed_params="type=deauth,sniff=true",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        active=True,
        capture=True,
    ),
    _c(
        "atk_deauth_manual",
        "attack",
        "Wi-Fi Attacks",
        "Deauth with custom source/destination",
        ATTACK,
        fixed_params="type=deauth,mode=manual",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        active=True,
    ),
    _c(
        "atk_beacon_random",
        "attack",
        "Wi-Fi Attacks",
        "Random SSID beacon spam",
        ATTACK,
        fixed_params="type=beacon,mode=random",
        active=True,
    ),
    _c(
        "atk_beacon_list",
        "attack",
        "Wi-Fi Attacks",
        "Named SSID beacon spam",
        ATTACK,
        fixed_params="type=beacon,mode=list",
        params=(_p("ssids", ParamKind.SSIDS, required=True),),
        active=True,
    ),
    _c(
        "atk_beacon_aplist",
        "attack",
        "Wi-Fi Attacks",
        "Clone AP beacon spam",
        ATTACK,
        fixed_params="type=beacon,mode=aplist",
        params=(_p("ssids", ParamKind.SSIDS, required=True),),
        active=True,
    ),
    _c(
        "atk_beacon_funny",
        "attack",
        "Wi-Fi Attacks",
        "Built-in humorous SSID beacon spam",
        ATTACK,
        fixed_params="type=beacon,mode=funny",
        active=True,
    ),
    _c(
        "atk_rickroll",
        "attack",
        "Wi-Fi Attacks",
        "Rick Roll beacon spam",
        ATTACK,
        fixed_params="type=rickroll",
        active=True,
    ),
    _c(
        "atk_probe",
        "attack",
        "Wi-Fi Attacks",
        "Probe request flood",
        ATTACK,
        fixed_params="type=probe",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        active=True,
    ),
    _c(
        "atk_badmsg",
        "attack",
        "Wi-Fi Attacks",
        "Bad message attack",
        ATTACK,
        fixed_params="type=badmsg",
        params=(
            _p("targeted", ParamKind.BOOL),
            _p("targets", ParamKind.TARGETS, required=True),
        ),
        active=True,
    ),
    _c(
        "atk_sleep",
        "attack",
        "Wi-Fi Attacks",
        "Association sleep attack",
        ATTACK,
        fixed_params="type=sleep",
        params=(
            _p("targeted", ParamKind.BOOL),
            _p("targets", ParamKind.TARGETS, required=True),
        ),
        active=True,
    ),
    # -- BLE Attacks (GATED) ---------------------------------------------
    _c(
        "atk_bt_apple",
        "attack",
        "BLE Attacks",
        "Sour Apple (iOS spam)",
        ATTACK,
        fixed_params="type=bt_apple",
        active=True,
    ),
    _c(
        "atk_bt_windows",
        "attack",
        "BLE Attacks",
        "SwiftPair (Windows spam)",
        ATTACK,
        fixed_params="type=bt_windows",
        active=True,
    ),
    _c(
        "atk_bt_samsung",
        "attack",
        "BLE Attacks",
        "Samsung BLE spam",
        ATTACK,
        fixed_params="type=bt_samsung",
        active=True,
    ),
    _c(
        "atk_bt_google",
        "attack",
        "BLE Attacks",
        "Google Fast Pair spam",
        ATTACK,
        fixed_params="type=bt_google",
        active=True,
    ),
    _c(
        "atk_bt_flipper",
        "attack",
        "BLE Attacks",
        "Flipper Zero spam",
        ATTACK,
        fixed_params="type=bt_flipper",
        active=True,
    ),
    _c(
        "atk_bt_all",
        "attack",
        "BLE Attacks",
        "BLE spam all types",
        ATTACK,
        fixed_params="type=bt_all",
        active=True,
    ),
    _c(
        "atk_bt_airtag",
        "attack",
        "BLE Attacks",
        "AirTag spoof (payload, MAC or last-scan index)",
        ATTACK,
        fixed_params="type=bt_airtag",
        # Firmware precedence: payload > mac > target. None is individually
        # required, but at least one identifier must be supplied (checked in
        # commands._validate_args by the catalogue's ``one_of`` rule below).
        params=(
            _p("payload", ParamKind.HEX),
            _p("mac", ParamKind.MAC),
            _p("target", ParamKind.INDEX),
        ),
        one_of=("payload", "mac", "target"),
        active=True,
    ),
    # -- Evil Portal (GATED where offensive; management audited) ---------
    _c(
        "portal_list",
        "portallist",
        "Evil Portal",
        "List stored portals",
        MANAGING,
    ),
    _c(
        "portal_start",
        "portalstart",
        "Evil Portal",
        "Start evil portal",
        ATTACK,
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("bssid", ParamKind.MAC),
            _p("channel", ParamKind.CHANNEL),
            _p("file", ParamKind.FILE, required=True),
            _p("deauth", ParamKind.BOOL),
        ),
        active=True,
    ),
    _c(
        "portal_stop",
        "portalstop",
        "Evil Portal",
        "Stop evil portal",
        MANAGING,
    ),
    _c(
        "portal_creds",
        "portalcreds",
        "Evil Portal",
        "Get captured credentials",
        ATTACK,
        capture=True,
    ),
    _c(
        "portal_clearcreds",
        "portalclearcreds",
        "Evil Portal",
        "Clear credentials",
        MANAGING,
        permanent="What the portal has collected is deleted from this Biscuit",
    ),
    _c(
        "portal_remote",
        "portalremote",
        "Evil Portal",
        "Fetch remote portal manifest",
        ATTACK,
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("password", ParamKind.CREDENTIAL, required=True),
        ),
        active=True,
    ),
    _c(
        "portal_download",
        "portaldownload",
        "Evil Portal",
        "Download portal to device",
        ATTACK,
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("password", ParamKind.CREDENTIAL, required=True),
            _p("file", ParamKind.FILE, required=True),
        ),
        active=True,
    ),
    _c(
        "portal_delete",
        "portaldelete",
        "Evil Portal",
        "Delete portal from device",
        MANAGING,
        permanent="The page is deleted from this Biscuit",
        params=(_p("file", ParamKind.FILE, required=True),),
    ),
    _c(
        "karma_start",
        "karmastart",
        "Evil Portal",
        "Start karma attack",
        ATTACK,
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("file", ParamKind.FILE, required=True),
            _p("channel", ParamKind.CHANNEL),
        ),
        active=True,
    ),
    _c(
        "karma_stop",
        "karmastop",
        "Evil Portal",
        "Stop karma attack",
        MANAGING,
    ),
]

INDEX: dict[str, CommandSpec] = {s.key: s for s in CATALOGUE}

# The longest BLE command frame we will ever emit. A deauth/attack command may
# carry the firmware's documented maximum of 25 targets, each up to four fields
# (two MACs, a channel and a 32-byte SSID), so the frame can legitimately be
# long; this ceiling admits that worst case and rejects anything absurd. Frame
# safety against injection comes from rejecting control characters in every
# value, not from this length.
MAX_COMMAND_LEN = 2048


def compose_params(spec: CommandSpec, validated: dict[str, str] | None = None) -> str:
    """Join a command's immutable identity params with validated operator params.

    ``validated`` is the already-checked ``name -> value`` map from
    ``commands._validate_args`` (never raw operator input). Identity params come
    first, in their declared order, then operator params in their declared order.
    """
    # Flag-style fixed params (e.g. "-d -l", "-f") are not "key=value" and never
    # carry operator params; emit them verbatim.
    if spec.fixed_params.strip().startswith("-"):
        return spec.fixed_params
    parts: list[str] = []
    if spec.fixed_params:
        parts.append(spec.fixed_params)
    for p in spec.params:
        if validated and p.name in validated:
            parts.append(f"{p.name}={validated[p.name]}")
    return ",".join(parts)


def build_cmd(spec: CommandSpec, validated: dict[str, str] | None = None) -> str:
    """Build the BLE command string: CMD:<command>:<params>.

    ``validated`` must be the output of ``commands._validate_args`` — a map of
    operator parameters that have already passed their allow-list rules. Nothing
    here is re-parsed from raw operator text.
    """
    return f"CMD:{spec.command}:{compose_params(spec, validated)}"


def by_category() -> dict[str, list[CommandSpec]]:
    out: dict[str, list[CommandSpec]] = {}
    for s in CATALOGUE:
        out.setdefault(s.category, []).append(s)
    return out
