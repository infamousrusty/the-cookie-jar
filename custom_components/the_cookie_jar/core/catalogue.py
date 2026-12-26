"""The documented Biscuit command catalogue, by category.

This is the command set copied from the Biscuit firmware's Terminal Commands
reference (supplied by the device owner) plus the BLE-confirmed core. Each entry
records how a command is sent over the documented BLE grammar
(``CMD:<command>:[params]``) and how this bridge must *handle* it.

Handling flags drive the safety controls:
  * ``attack``  — an offensive capability. MUST be master-enabled, requires an
    explicit per-invocation confirmation, and every invocation is audit-logged.
    These are OFF the default surface.
  * ``audit``   — sensitive/management command: audit-logged (no confirm gate),
    e.g. stopping an attack, deleting a portal, bulk firmware update.
  * ``capture`` — captures credential/handshake material (PMKID/EAPOL): audit-
    logged. Carries data-protection / interception-law weight (see
    docs/legal-compliance.md).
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
# The firmware caps a deauth/attack target list at 25 entries.
MAX_TARGETS = 25


@dataclass(frozen=True)
class CommandSpec:
    key: str  # unique id used by the "run" command
    command: str  # base token sent as CMD:<command>:<params>
    category: str
    summary: str
    fixed_params: str = ""  # immutable identity params (e.g. "type=deauth,mode=basic")
    params: tuple[ParamSpec, ...] = ()  # operator-settable params (allow-list)
    one_of: tuple[str, ...] = ()  # at least one of these params must be supplied
    attack: bool = False  # master-enable + confirm + audit
    audit: bool = False  # audit-logged (no confirm gate)
    active: bool = False  # transmits/probes (not passive)
    capture: bool = False  # captures credential/handshake material

    @property
    def requires_args(self) -> bool:
        """True if the operator must supply at least one required parameter."""
        return any(p.required for p in self.params)

    @property
    def gated(self) -> bool:
        return self.attack

    @property
    def audited(self) -> bool:
        return self.attack or self.audit or self.capture


def _c(*a, **k) -> CommandSpec:
    return CommandSpec(*a, **k)


def _p(name: str, kind: ParamKind, required: bool = False, allowed=None) -> ParamSpec:
    return ParamSpec(
        name=name,
        kind=kind,
        required=required,
        allowed=frozenset(allowed) if allowed is not None else None,
    )


CATALOGUE: list[CommandSpec] = [
    # -- Bulk Firmware ----------------------------------------------------
    _c("fw_updateall", "updateall", "Bulk Firmware", "Update firmware on all nodes", audit=True),
    # -- Device management ------------------------------------------------
    # Clears every phone bond stored on the Biscuit, then disconnects. Logged.
    _c("bond_clearall", "bondclearall", "Device management", "Reset saved phone bonds", audit=True),
    # -- Wi-Fi Scanning (default surface) --------------------------------
    _c("scan_ap", "scanap", "Wi-Fi Scanning", "Wi-Fi AP scan (2.4/5 GHz)"),
    _c("scan_sta", "scansta", "Wi-Fi Scanning", "Wi-Fi station scan"),
    _c("scan_all", "scanall", "Wi-Fi Scanning", "Wi-Fi APs + stations"),
    _c("sniff_beacon", "sniffbeacon", "Wi-Fi Scanning", "Sniff beacons"),
    _c("sniff_probe", "sniffprobe", "Wi-Fi Scanning", "Sniff probe requests"),
    _c("sniff_deauth", "sniffdeauth", "Wi-Fi Scanning", "Sniff deauth frames"),
    # Hears what a Pwnagotchi announces of itself; it captures no handshake.
    _c("sniff_pwn", "sniffpwn", "Wi-Fi Scanning", "Pwnagotchi detection"),
    _c("sniff_pinescan", "sniffpinescan", "Wi-Fi Scanning", "Pineapple detection"),
    _c("sniff_multissid", "sniffmultissid", "Wi-Fi Scanning", "Multi-SSID AP detection"),
    _c("sniff_pmkid", "sniffpmkid", "Wi-Fi Scanning", "PMKID capture", capture=True),
    # These two send deauthentication frames to make devices reconnect: an
    # attack on whoever is in range, whatever else they record.
    _c(
        "sniff_pmkid_d",
        "sniffpmkid",
        "Wi-Fi Attacks",
        "PMKID capture (deauth)",
        fixed_params="-d",
        attack=True,
        capture=True,
        active=True,
    ),
    _c(
        "sniff_pmkid_dl",
        "sniffpmkid",
        "Wi-Fi Attacks",
        "PMKID capture (deauth, selected networks)",
        fixed_params="-d -l",
        attack=True,
        capture=True,
        active=True,
    ),
    _c(
        "sniff_pmkid_channels",
        "sniffpmkid",
        "Wi-Fi Scanning",
        "PMKID capture on channels",
        params=(_p("channels", ParamKind.CHANNELS, required=True),),
        capture=True,
    ),
    _c("packetmonitor", "packetmonitor", "Wi-Fi Scanning", "Packet monitor", capture=True),
    # Counts frames by kind (DATA:STATS) and records none of them.
    _c("packetcount", "packetcount", "Wi-Fi Scanning", "Packet statistics"),
    _c("channelanalyze", "channelanalyze", "Wi-Fi Scanning", "Channel analyser"),
    _c("stopscan", "stopscan", "Wi-Fi Scanning", "Stop current scan"),
    _c("stopscan_f", "stopscan", "Wi-Fi Scanning", "Force stop scan", fixed_params="-f"),
    # -- Wi-Fi Scanners (active) -----------------------------------------
    _c("scan_ping", "scanping", "Wi-Fi Scanners", "Ping sweep", active=True),
    _c("scan_arp", "scanarp", "Wi-Fi Scanners", "ARP scan", active=True),
    _c("scan_ports", "scanports", "Wi-Fi Scanners", "Port scan", active=True),
    _c("scan_ssh", "scanssh", "Wi-Fi Scanners", "SSH service scan", active=True),
    _c("scan_telnet", "scantelnet", "Wi-Fi Scanners", "Telnet service scan", active=True),
    # -- Wardriving (active; the records carry no position) --------------
    _c("wardrive", "wardrive", "Wardriving", "Wi-Fi wardrive", active=True),
    _c("wardrive5g", "wardrive5g", "Wardriving", "Wi-Fi wardrive (5 GHz only)", active=True),
    _c("btwardrive", "btwardrive", "Wardriving", "Bluetooth wardrive", active=True),
    _c("flockwardrive", "flockwardrive", "Wardriving", "Flock-camera wardrive", active=True),
    _c("btflockwardrive", "btflockwardrive", "Wardriving", "BT Flock wardrive", active=True),
    _c("wardriveall", "wardriveall", "Wardriving", "Combined wardrive", active=True),
    # -- Bluetooth Scanning (default surface) ----------------------------
    # Parameterised scan: sniffbt type=<one of BT_SCAN_TYPES>.
    _c(
        "sniffbt",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan by type",
        params=(_p("type", ParamKind.ENUM, required=True, allowed=BT_SCAN_TYPES),),
    ),
    # No-argument preset (the device-page button and quick runs use this).
    _c("sniffbt_all", "sniffbt", "Bluetooth Scanning", "BT scan (all)", fixed_params="type=all"),
    _c("sniffskim", "sniffskim", "Bluetooth Scanning", "Skimmer detection"),
    # Flock IE-fingerprint scan (C5 1.5.8+; dual-radio also WROOM 1.5.7+). All
    # three arguments are mandatory per the firmware reference.
    _c(
        "flocksig",
        "flocksig",
        "Bluetooth Scanning",
        "Flock IE-fingerprint scan",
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
        fixed_params="type=deauth,mode=basic",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        attack=True,
        active=True,
    ),
    _c(
        "atk_deauth_targeted",
        "attack",
        "Wi-Fi Attacks",
        "Deauth specific stations",
        fixed_params="type=deauth,mode=targeted",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        attack=True,
        active=True,
    ),
    _c(
        "atk_deauth_sniff",
        "attack",
        "Wi-Fi Attacks",
        "Deauth + EAPOL capture",
        fixed_params="type=deauth,sniff=true",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        attack=True,
        active=True,
        capture=True,
    ),
    _c(
        "atk_deauth_manual",
        "attack",
        "Wi-Fi Attacks",
        "Deauth with custom source/destination",
        fixed_params="type=deauth,mode=manual",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        attack=True,
        active=True,
    ),
    _c(
        "atk_beacon_random",
        "attack",
        "Wi-Fi Attacks",
        "Random SSID beacon spam",
        fixed_params="type=beacon,mode=random",
        attack=True,
        active=True,
    ),
    _c(
        "atk_beacon_list",
        "attack",
        "Wi-Fi Attacks",
        "Named SSID beacon spam",
        fixed_params="type=beacon,mode=list",
        params=(_p("ssids", ParamKind.SSIDS, required=True),),
        attack=True,
        active=True,
    ),
    _c(
        "atk_beacon_aplist",
        "attack",
        "Wi-Fi Attacks",
        "Clone AP beacon spam",
        fixed_params="type=beacon,mode=aplist",
        params=(_p("ssids", ParamKind.SSIDS, required=True),),
        attack=True,
        active=True,
    ),
    _c(
        "atk_beacon_funny",
        "attack",
        "Wi-Fi Attacks",
        "Built-in humorous SSID beacon spam",
        fixed_params="type=beacon,mode=funny",
        attack=True,
        active=True,
    ),
    _c(
        "atk_rickroll",
        "attack",
        "Wi-Fi Attacks",
        "Rick Roll beacon spam",
        fixed_params="type=rickroll",
        attack=True,
        active=True,
    ),
    _c(
        "atk_probe",
        "attack",
        "Wi-Fi Attacks",
        "Probe request flood",
        fixed_params="type=probe",
        params=(_p("targets", ParamKind.TARGETS, required=True),),
        attack=True,
        active=True,
    ),
    _c(
        "atk_badmsg",
        "attack",
        "Wi-Fi Attacks",
        "Bad message attack",
        fixed_params="type=badmsg",
        params=(
            _p("targeted", ParamKind.BOOL),
            _p("targets", ParamKind.TARGETS, required=True),
        ),
        attack=True,
        active=True,
    ),
    _c(
        "atk_sleep",
        "attack",
        "Wi-Fi Attacks",
        "Association sleep attack",
        fixed_params="type=sleep",
        params=(
            _p("targeted", ParamKind.BOOL),
            _p("targets", ParamKind.TARGETS, required=True),
        ),
        attack=True,
        active=True,
    ),
    # -- BLE Attacks (GATED) ---------------------------------------------
    _c(
        "atk_bt_apple",
        "attack",
        "BLE Attacks",
        "Sour Apple (iOS spam)",
        fixed_params="type=bt_apple",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_windows",
        "attack",
        "BLE Attacks",
        "SwiftPair (Windows spam)",
        fixed_params="type=bt_windows",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_samsung",
        "attack",
        "BLE Attacks",
        "Samsung BLE spam",
        fixed_params="type=bt_samsung",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_google",
        "attack",
        "BLE Attacks",
        "Google Fast Pair spam",
        fixed_params="type=bt_google",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_flipper",
        "attack",
        "BLE Attacks",
        "Flipper Zero spam",
        fixed_params="type=bt_flipper",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_all",
        "attack",
        "BLE Attacks",
        "BLE spam all types",
        fixed_params="type=bt_all",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_airtag",
        "attack",
        "BLE Attacks",
        "AirTag spoof (payload, MAC or last-scan index)",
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
        attack=True,
        active=True,
    ),
    # -- Evil Portal (GATED where offensive; management audited) ---------
    _c("portal_list", "portallist", "Evil Portal", "List stored portals", audit=True),
    _c(
        "portal_start",
        "portalstart",
        "Evil Portal",
        "Start evil portal",
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("bssid", ParamKind.MAC),
            _p("channel", ParamKind.CHANNEL),
            _p("file", ParamKind.FILE, required=True),
            _p("deauth", ParamKind.BOOL),
        ),
        attack=True,
        active=True,
    ),
    _c("portal_stop", "portalstop", "Evil Portal", "Stop evil portal", audit=True),
    _c(
        "portal_creds",
        "portalcreds",
        "Evil Portal",
        "Get captured credentials",
        attack=True,
        capture=True,
    ),
    _c("portal_clearcreds", "portalclearcreds", "Evil Portal", "Clear credentials", audit=True),
    _c(
        "portal_remote",
        "portalremote",
        "Evil Portal",
        "Fetch remote portal manifest",
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("password", ParamKind.CREDENTIAL, required=True),
        ),
        attack=True,
        active=True,
    ),
    _c(
        "portal_download",
        "portaldownload",
        "Evil Portal",
        "Download portal to device",
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("password", ParamKind.CREDENTIAL, required=True),
            _p("file", ParamKind.FILE, required=True),
        ),
        attack=True,
        active=True,
    ),
    _c(
        "portal_delete",
        "portaldelete",
        "Evil Portal",
        "Delete portal from device",
        params=(_p("file", ParamKind.FILE, required=True),),
        audit=True,
    ),
    _c(
        "karma_start",
        "karmastart",
        "Evil Portal",
        "Start karma attack",
        params=(
            _p("ssid", ParamKind.SSID, required=True),
            _p("file", ParamKind.FILE, required=True),
            _p("channel", ParamKind.CHANNEL),
        ),
        attack=True,
        active=True,
    ),
    _c("karma_stop", "karmastop", "Evil Portal", "Stop karma attack", audit=True),
]

INDEX: dict[str, CommandSpec] = {s.key: s for s in CATALOGUE}

# Base command tokens that always halt activity — allowed without a confirm so an
# operator can always stop, even with attacks disabled.
STOP_COMMANDS = {"stopscan", "portalstop", "karmastop"}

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
