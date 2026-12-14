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

Nothing here performs an attack; it describes command strings the owner's device
already accepts. The offensive capability lives in the vendor firmware. See
docs/command-catalogue.md for the full reference and the lawful-use rules.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CommandSpec:
    key: str  # unique id used by the "run" command
    command: str  # base token sent as CMD:<command>:<params>
    category: str
    summary: str
    default_params: str = ""  # params for fixed commands (e.g. "type=all")
    requires_args: bool = False  # operator must supply real args (targets, etc.)
    attack: bool = False  # master-enable + confirm + audit
    audit: bool = False  # audit-logged (no confirm gate)
    active: bool = False  # transmits/probes (not passive)
    capture: bool = False  # captures credential/handshake material

    @property
    def gated(self) -> bool:
        return self.attack

    @property
    def audited(self) -> bool:
        return self.attack or self.audit or self.capture


def _c(*a, **k) -> CommandSpec:
    return CommandSpec(*a, **k)


CATALOGUE: list[CommandSpec] = [
    # -- Bulk Firmware ----------------------------------------------------
    _c("fw_updateall", "updateall", "Bulk Firmware", "Update firmware on all nodes", audit=True),
    # -- Wi-Fi Scanning (default surface) --------------------------------
    _c("scan_ap", "scanap", "Wi-Fi Scanning", "Wi-Fi AP scan (2.4/5 GHz)"),
    _c("scan_sta", "scansta", "Wi-Fi Scanning", "Wi-Fi station scan"),
    _c("scan_all", "scanall", "Wi-Fi Scanning", "Wi-Fi APs + stations"),
    _c("sniff_beacon", "sniffbeacon", "Wi-Fi Scanning", "Sniff beacons"),
    _c("sniff_probe", "sniffprobe", "Wi-Fi Scanning", "Sniff probe requests"),
    _c("sniff_deauth", "sniffdeauth", "Wi-Fi Scanning", "Sniff deauth frames"),
    _c("sniff_pwn", "sniffpwn", "Wi-Fi Scanning", "Sniff Pwnagotchi", capture=True),
    _c("sniff_pinescan", "sniffpinescan", "Wi-Fi Scanning", "Pineapple detection"),
    _c("sniff_multissid", "sniffmultissid", "Wi-Fi Scanning", "Multi-SSID AP detection"),
    _c("sniff_pmkid", "sniffpmkid", "Wi-Fi Scanning", "PMKID capture", capture=True),
    _c(
        "sniff_pmkid_d",
        "sniffpmkid",
        "Wi-Fi Scanning",
        "PMKID capture (deauth)",
        default_params="-d",
        capture=True,
        active=True,
    ),
    _c(
        "sniff_pmkid_dl",
        "sniffpmkid",
        "Wi-Fi Scanning",
        "PMKID capture (deauth, loop)",
        default_params="-d -l",
        capture=True,
        active=True,
    ),
    _c(
        "sniff_pmkid_channels",
        "sniffpmkid",
        "Wi-Fi Scanning",
        "PMKID capture on channels",
        default_params="channels=1,6,11",
        requires_args=True,
        capture=True,
    ),
    _c("packetmonitor", "packetmonitor", "Wi-Fi Scanning", "Packet monitor", capture=True),
    _c("channelanalyze", "channelanalyze", "Wi-Fi Scanning", "Channel analyser"),
    _c("stopscan", "stopscan", "Wi-Fi Scanning", "Stop current scan"),
    _c("stopscan_f", "stopscan", "Wi-Fi Scanning", "Force stop scan", default_params="-f"),
    # -- Wi-Fi Scanners (active) -----------------------------------------
    _c("scan_ping", "scanping", "Wi-Fi Scanners", "Ping sweep", active=True),
    _c("scan_arp", "scanarp", "Wi-Fi Scanners", "ARP scan", active=True),
    _c("scan_ports", "scanports", "Wi-Fi Scanners", "Port scan", active=True),
    _c("scan_ssh", "scanssh", "Wi-Fi Scanners", "SSH service scan", active=True),
    _c("scan_telnet", "scantelnet", "Wi-Fi Scanners", "Telnet service scan", active=True),
    # -- Wardriving (active + GPS logging) -------------------------------
    _c("wardrive", "wardrive", "Wardriving", "Wi-Fi wardrive", active=True),
    _c("btwardrive", "btwardrive", "Wardriving", "Bluetooth wardrive", active=True),
    _c("flockwardrive", "flockwardrive", "Wardriving", "Flock-camera wardrive", active=True),
    _c("btflockwardrive", "btflockwardrive", "Wardriving", "BT Flock wardrive", active=True),
    _c("wardriveall", "wardriveall", "Wardriving", "Combined wardrive", active=True),
    # -- Bluetooth Scanning (default surface) ----------------------------
    _c("sniffbt_all", "sniffbt", "Bluetooth Scanning", "BT scan (all)", default_params="type=all"),
    _c(
        "sniffbt_airtag",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan (AirTag)",
        default_params="type=airtag",
    ),
    _c(
        "sniffbt_flipper",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan (Flipper)",
        default_params="type=flipper",
    ),
    _c(
        "sniffbt_flock",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan (Flock)",
        default_params="type=flock",
    ),
    _c(
        "sniffbt_axon",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan (Axon)",
        default_params="type=axon",
    ),
    _c(
        "sniffbt_meshtastic",
        "sniffbt",
        "Bluetooth Scanning",
        "BT scan (Meshtastic)",
        default_params="type=meshtastic",
    ),
    _c("sniffskim", "sniffskim", "Bluetooth Scanning", "Skimmer detection"),
    # -- Wi-Fi Attacks (GATED) -------------------------------------------
    _c(
        "atk_deauth_basic",
        "attack",
        "Wi-Fi Attacks",
        "Deauth by AP",
        default_params="type=deauth,mode=basic",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "atk_deauth_targeted",
        "attack",
        "Wi-Fi Attacks",
        "Deauth specific stations",
        default_params="type=deauth,mode=targeted",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "atk_deauth_sniff",
        "attack",
        "Wi-Fi Attacks",
        "Deauth + EAPOL capture",
        default_params="type=deauth,sniff=true",
        requires_args=True,
        attack=True,
        active=True,
        capture=True,
    ),
    _c(
        "atk_beacon_random",
        "attack",
        "Wi-Fi Attacks",
        "Random SSID beacon spam",
        default_params="type=beacon,mode=random",
        attack=True,
        active=True,
    ),
    _c(
        "atk_beacon_list",
        "attack",
        "Wi-Fi Attacks",
        "Named SSID beacon spam",
        default_params="type=beacon,mode=list",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "atk_beacon_aplist",
        "attack",
        "Wi-Fi Attacks",
        "Clone AP beacon spam",
        default_params="type=beacon,mode=aplist",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "atk_rickroll",
        "attack",
        "Wi-Fi Attacks",
        "Rick Roll beacon spam",
        default_params="type=rickroll",
        attack=True,
        active=True,
    ),
    _c(
        "atk_probe",
        "attack",
        "Wi-Fi Attacks",
        "Probe request flood",
        default_params="type=probe",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "atk_badmsg",
        "attack",
        "Wi-Fi Attacks",
        "Bad message attack",
        default_params="type=badmsg",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "atk_sleep",
        "attack",
        "Wi-Fi Attacks",
        "Association sleep attack",
        default_params="type=sleep",
        requires_args=True,
        attack=True,
        active=True,
    ),
    # -- BLE Attacks (GATED) ---------------------------------------------
    _c(
        "atk_bt_apple",
        "attack",
        "BLE Attacks",
        "Sour Apple (iOS spam)",
        default_params="type=bt_apple",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_windows",
        "attack",
        "BLE Attacks",
        "SwiftPair (Windows spam)",
        default_params="type=bt_windows",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_samsung",
        "attack",
        "BLE Attacks",
        "Samsung BLE spam",
        default_params="type=bt_samsung",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_google",
        "attack",
        "BLE Attacks",
        "Google Fast Pair spam",
        default_params="type=bt_google",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_flipper",
        "attack",
        "BLE Attacks",
        "Flipper Zero spam",
        default_params="type=bt_flipper",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_all",
        "attack",
        "BLE Attacks",
        "BLE spam all types",
        default_params="type=bt_all",
        attack=True,
        active=True,
    ),
    _c(
        "atk_bt_airtag",
        "attack",
        "BLE Attacks",
        "AirTag spoof by MAC",
        default_params="type=bt_airtag",
        requires_args=True,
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
        requires_args=True,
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
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "portal_download",
        "portaldownload",
        "Evil Portal",
        "Download portal to device",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c(
        "portal_delete",
        "portaldelete",
        "Evil Portal",
        "Delete portal from device",
        requires_args=True,
        audit=True,
    ),
    _c(
        "karma_start",
        "karmastart",
        "Evil Portal",
        "Start karma attack",
        requires_args=True,
        attack=True,
        active=True,
    ),
    _c("karma_stop", "karmastop", "Evil Portal", "Stop karma attack", audit=True),
]

INDEX: dict[str, CommandSpec] = {s.key: s for s in CATALOGUE}

# Base command tokens that always halt activity — allowed without a confirm so an
# operator can always stop, even with attacks disabled.
STOP_COMMANDS = {"stopscan", "portalstop", "karmastop"}


def build_cmd(spec: CommandSpec, args: str = "") -> str:
    """Build the BLE command string: CMD:<command>:<params>."""
    params = args.strip() if args and args.strip() else spec.default_params
    return f"CMD:{spec.command}:{params}"


def by_category() -> dict[str, list[CommandSpec]]:
    out: dict[str, list[CommandSpec]] = {}
    for s in CATALOGUE:
        out.setdefault(s.category, []).append(s)
    return out
