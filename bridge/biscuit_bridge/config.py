"""Bridge configuration loading and validation.

Config is read from a TOML file (see ``config.example.toml``) with environment
variable overrides, so the same package runs standalone (systemd, a container)
and as the Home Assistant add-on, whose launcher renders the TOML from the
add-on options and passes only the secrets in the environment.

Secrets (MQTT password, MAC-hash key, TLS material) are NEVER written to the
repo. They come from the environment or from files referenced by path.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .access import IpNetwork, check_listener, parse_peers
from .identity import MIN_KEY_BYTES, MacMode
from .legal import normalise_region
from .map_tiles import MapSettings, map_settings

log = logging.getLogger("biscuit_bridge.config")

MQTT_CONNECTIONS = frozenset({"ask", "homeassistant", "tls"})


@dataclass
class SerialConfig:
    port: str = "/dev/ttyUSB0"
    baud: int = 115200
    # seconds; reconnect backoff is capped at this
    reconnect_max: float = 30.0


@dataclass
class BleConfig:
    # How often to re-scan for Biscuit devices in range (seconds).
    discover_interval: float = 30.0
    discover_timeout: float = 8.0
    # Optionally auto-connect to a specific device on start (BLE address).
    auto_connect: str | None = None
    # Restore a link that ends without being asked to, and the one of the last
    # run after a restart (link.py).
    auto_reconnect: bool = True
    # Where the Biscuit to go back to after a restart is kept. Empty: nowhere.
    link_state: str = ""
    # Seconds of inactivity after which an idle connection is dropped so the
    # phone app / another host can take the single allowed central slot.
    idle_disconnect: float = 0.0  # 0 = never auto-disconnect


@dataclass
class WebUiConfig:
    enabled: bool = True
    # The UI has no authentication of its own, so it listens on loopback unless
    # the deployment says otherwise. The add-on's launcher binds all interfaces
    # (ingress reaches the container over the internal Docker network) and sets
    # allowed_peers to the ingress gateway, so no other container can use it.
    host: str = "127.0.0.1"
    port: int = 8099
    # Addresses or CIDR ranges that may connect; everyone else gets 403. Empty
    # means no restriction, which is accepted on a loopback bind only: off
    # loopback, validate() refuses an empty list. See access.py.
    allowed_peers: tuple[IpNetwork, ...] = ()
    # The map's tile server: none unless the operator names one (map_tiles.py).
    map: MapSettings = field(default_factory=MapSettings)


@dataclass
class CaptureConfig:
    # Whether an administrator may record a short window of a Biscuit's raw
    # lines in the interface (ADR-0027). Off unless the operator turns it on.
    enabled: bool = False


@dataclass
class BoardsConfig:
    # Where the list of boards other than a Biscuit is kept (boards.py, ADR-0070).
    # Empty: the interface offers none, because there is nowhere to keep them.
    registry: str = ""
    # The serial ports that a board may be on. Any other is left alone.
    ports: tuple[str, ...] = ()
    # The socket at which gateways bring the serial devices of other machines
    # (gateways.py, ADR-0083). Empty: none.
    gateways: str = ""


@dataclass
class ReceiverConfig:
    # Admin socket of the wardrive receiver service, when one runs beside the
    # bridge (the add-on sets this when the receiver is enabled). With it, the
    # admin UI can register upload nodes and issue their tokens. Unset, the UI
    # says the receiver is not enabled and offers nothing.
    admin_socket: str | None = None
    # Where the app remembers which of its own devices are to be kept there
    # (recorder.py, ADR-0093). Empty: none can be.
    keeping: str = ""
    # Where it is remembered which senders Home Assistant was told of
    # (receiver_senders.py). Set also while the receiver is off: they are taken back then.
    announced: str = ""


@dataclass
class RadioConfig:
    """The software radio that runs beside the bridge in the add-on (ADR-0060)."""

    # Whether there is one to be had here at all. The add-on says so.
    offered: bool = False
    # Where it answers, if it is switched on. The interface passes requests on to there.
    socket: str = ""
    # The files of its pages.
    pages: str = ""
    # The add-on's option: the USB stick that this container may open.
    stick: str = ""
    # The add-on's option: whether radios on other machines may join (ADR-0061).
    machines: bool = False
    # Where a choice is remembered whose stick is not plugged in (radio_sticks.py).
    remembered: str = ""


@dataclass
class HomeAssistantConfig:
    # Show and drive the Biscuits Home Assistant reaches through its Bluetooth
    # proxies (ADR-0016). Needs a Supervisor: the add-on turns it on, and its
    # manifest grants the Core API access it uses.
    devices: bool = False
    # Add this app to Home Assistant's sidebar the first time it runs, and
    # remember here that it was done (supervisor.offer_sidebar_entry). Empty:
    # never. Needs a Supervisor.
    sidebar_marker: str = ""
    # Where the app's installer of the Home Assistant integration says what
    # came of it (ha_setup.py, ADR-0034). Empty: nothing installs it here.
    integration_status: str = ""
    # Remember here which of the changed copies that the installer has kept were
    # reported in Home Assistant (ha_setup.py). Empty: report them at every start.
    changed_marker: str = ""


@dataclass
class AttacksConfig:
    # Master switch for offensive commands. OFF by default. Even when True, each
    # attack invocation still needs an explicit per-invocation confirmation.
    enabled: bool = False
    # Append-only audit log of every attack/sensitive command invocation
    # (allowed or refused). Required by the owner's handling rules.
    audit_log: str = "/config/biscuit-audit.log"


@dataclass
class LegalConfig:
    # First-run legal interlock. require_acceptance gates offensive commands on a
    # recorded, current terms acceptance for this node (the first of the three
    # interlocks). Keep it True; turning it off removes a legal control.
    require_acceptance: bool = True
    # Region whose terms variant applies (see legal.REGIONS / normalise_region).
    # Accepts a region code, country code, or locale; defaults to the safe
    # fallback until the operator sets it.
    region: str = "international"
    # Append-only, tamper-evident ledger of acceptances. Keep it on persistent
    # storage; ship it to WORM/append-only storage for high-assurance use.
    acceptance_log: str = "/config/biscuit-acceptance.jsonl"


@dataclass
class MqttConfig:
    # How the broker is found and reached (preflight.py):
    #   "tls"            the settings below, over verified TLS. The default.
    #   "homeassistant"  the broker the Home Assistant Supervisor announces, on
    #                    the host's internal network. Add-on only.
    #   "ask"            nothing has been chosen yet (the add-on's default).
    connection: str = "tls"
    # "homeassistant" accepts the official Mosquitto app as provider. Naming
    # another app's slug here accepts that one instead.
    service_provider: str | None = None
    host: str = "homeassistant.local"
    port: int = 8883
    username: str = "biscuit-node"
    password: str = ""  # from env MQTT_PASSWORD
    # False is plain MQTT, not encrypted: honoured for a broker on this host or
    # on a local network (private, link-local or unique-local addresses, on
    # every attempt); for any other address it is a set-up finding and nothing
    # connects. Logged at every start and shown as the "local" or "plain" tier.
    tls: bool = True
    # Path to the CA bundle that signed the broker cert. Required when tls=True.
    ca_cert: str | None = None
    # Optional mutual-TLS client cert/key for per-node authentication.
    client_cert: str | None = None
    client_key: str | None = None
    # Reject the broker cert if its hostname does not match. Keep True.
    tls_insecure: bool = False


@dataclass
class PrivacyConfig:
    mac_mode: MacMode = MacMode.HASHED
    # Secret key for HASHED mode, from env MAC_HASH_KEY (hex or utf-8).
    mac_hash_key: bytes = b""
    # Drop observations whose RSSI is weaker than this (noise floor / far field).
    min_rssi: int = -95
    # Drop locally-administered (randomised) MACs entirely if True.
    drop_randomised: bool = False


@dataclass
class NodeConfig:
    # Stable identifier for this node; becomes the MQTT topic root segment.
    node_id: str = "node-01"
    # Human label surfaced to Home Assistant.
    name: str = "Cookie Jar Node 01"
    # MQTT discovery prefix Home Assistant listens on.
    discovery_prefix: str = "homeassistant"
    # Root of this fleet's own topic tree.
    base_topic: str = "biscuit"


@dataclass
class BridgeConfig:
    # Primary transport to the Biscuit. "ble" uses the documented GATT control
    # surface (observe + control); "uart" is the optional passive inter-MCU tap
    # (observe only). Default BLE.
    transport: str = "ble"
    # True when the Home Assistant add-on's launcher rendered this file. It
    # only changes how settings are named to the operator (the add-on's option
    # is mqtt_ca_cert, this file's is mqtt.ca_cert) and where they are told to
    # put certificates.
    addon: bool = False
    serial: SerialConfig = field(default_factory=SerialConfig)
    ble: BleConfig = field(default_factory=BleConfig)
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    node: NodeConfig = field(default_factory=NodeConfig)
    webui: WebUiConfig = field(default_factory=WebUiConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    boards: BoardsConfig = field(default_factory=BoardsConfig)
    receiver: ReceiverConfig = field(default_factory=ReceiverConfig)
    radio: RadioConfig = field(default_factory=RadioConfig)
    homeassistant: HomeAssistantConfig = field(default_factory=HomeAssistantConfig)
    attacks: AttacksConfig = field(default_factory=AttacksConfig)
    legal: LegalConfig = field(default_factory=LegalConfig)

    def validate(self) -> None:
        if self.transport not in ("ble", "uart"):
            raise ValueError("transport must be 'ble' or 'uart'")
        if self.mqtt.connection not in MQTT_CONNECTIONS:
            raise ValueError(
                "mqtt.connection must be one of: " + ", ".join(sorted(MQTT_CONNECTIONS))
            )
        # The broker's settings are not checked here. One that cannot be used
        # stops the broker connection, not the bridge, and is reported as a
        # set-up finding (preflight.py): the interface has to be running to
        # say what is missing.
        if (
            self.privacy.mac_mode == MacMode.HASHED
            and len(self.privacy.mac_hash_key) < MIN_KEY_BYTES
        ):
            raise ValueError(
                f"privacy.mac_mode=hashed requires MAC_HASH_KEY of >= {MIN_KEY_BYTES} bytes"
            )
        if not self.node.node_id.replace("-", "").replace("_", "").isalnum():
            raise ValueError("node.node_id must be alphanumeric with - or _ only")
        if self.webui.enabled:
            check_listener(self.webui.host, self.webui.allowed_peers)
        socket_path = self.receiver.admin_socket
        if socket_path is not None and not Path(socket_path).is_absolute():
            raise ValueError("receiver.admin_socket must be an absolute path")
        for name in ("socket", "pages", "remembered"):
            path = getattr(self.radio, name)
            if path and not Path(path).is_absolute():
                raise ValueError(f"radio.{name} must be an absolute path")
        if self.radio.offered and not self.radio.remembered:
            raise ValueError("radio.offered needs radio.remembered")


def _coerce_key(value: str) -> bytes:
    """Accept either a hex string or raw utf-8 for the MAC hash key."""
    value = value.strip()
    if not value:
        return b""
    try:
        return bytes.fromhex(value)
    except ValueError:
        return value.encode("utf-8")


def load(path: str | None = None) -> BridgeConfig:
    data: dict = {}
    if path and Path(path).is_file():
        with open(path, "rb") as fh:
            data = tomllib.load(fh)

    cfg = BridgeConfig()
    addon = data.get("addon", False)
    if not isinstance(addon, bool):
        raise ValueError("addon must be true or false")
    cfg.addon = addon
    cfg.transport = (
        os.environ.get("TRANSPORT", data.get("transport", cfg.transport)).strip().lower()
    )

    s = data.get("serial", {})
    cfg.serial = SerialConfig(
        port=os.environ.get("SERIAL_PORT", s.get("port", cfg.serial.port)),
        baud=int(os.environ.get("SERIAL_BAUD", s.get("baud", cfg.serial.baud))),
        reconnect_max=float(s.get("reconnect_max", cfg.serial.reconnect_max)),
    )

    b = data.get("ble", {})
    auto_reconnect = b.get("auto_reconnect", cfg.ble.auto_reconnect)
    if not isinstance(auto_reconnect, bool):
        raise ValueError("ble.auto_reconnect must be true or false")
    link_state = b.get("link_state", cfg.ble.link_state)
    if not isinstance(link_state, str):
        raise ValueError("ble.link_state must be a path")
    cfg.ble = BleConfig(
        discover_interval=float(b.get("discover_interval", cfg.ble.discover_interval)),
        discover_timeout=float(b.get("discover_timeout", cfg.ble.discover_timeout)),
        auto_connect=os.environ.get("BLE_AUTO_CONNECT", b.get("auto_connect")) or None,
        auto_reconnect=auto_reconnect,
        link_state=link_state,
        idle_disconnect=float(b.get("idle_disconnect", cfg.ble.idle_disconnect)),
    )

    w = data.get("webui", {})
    cfg.webui = WebUiConfig(
        enabled=bool(w.get("enabled", cfg.webui.enabled)),
        host=str(w.get("host", cfg.webui.host)),
        port=int(os.environ.get("WEBUI_PORT", w.get("port", cfg.webui.port))),
        allowed_peers=parse_peers(w.get("allowed_peers", [])),
        map=map_settings(w.get("map_tile_url"), w.get("map_tile_attribution", "")),
    )
    if cfg.webui.map.refused:
        # A display setting does not stop the bridge: the map says why too.
        log.warning("webui.map_tile_url not used (%s); the map has no tiles", cfg.webui.map.refused)

    capture_enabled = data.get("capture", {}).get("enabled", False)
    if not isinstance(capture_enabled, bool):
        raise ValueError("capture.enabled must be true or false")
    cfg.capture = CaptureConfig(enabled=capture_enabled)

    listed = data.get("boards", {})
    registry, ports = listed.get("registry", ""), listed.get("ports", [])
    if not isinstance(registry, str) or (registry and not Path(registry).is_absolute()):
        raise ValueError("boards.registry must be an absolute path")
    if not isinstance(ports, list) or not all(isinstance(port, str) and port for port in ports):
        raise ValueError("boards.ports must be a list of device paths")
    gateways = listed.get("gateways", "")
    if not isinstance(gateways, str) or (gateways and not Path(gateways).is_absolute()):
        raise ValueError("boards.gateways must be an absolute path")
    cfg.boards = BoardsConfig(registry=registry, ports=tuple(ports), gateways=gateways)

    r = data.get("receiver", {})
    admin_socket = r.get("admin_socket")
    if admin_socket is not None and (not isinstance(admin_socket, str) or not admin_socket):
        raise ValueError("receiver.admin_socket must be a non-empty path")
    keeping = r.get("keeping", "")
    if not isinstance(keeping, str) or (keeping and not Path(keeping).is_absolute()):
        raise ValueError("receiver.keeping must be an absolute path")
    announced = r.get("announced", "")
    if not isinstance(announced, str) or (announced and not Path(announced).is_absolute()):
        raise ValueError("receiver.announced must be an absolute path")
    cfg.receiver = ReceiverConfig(admin_socket=admin_socket, keeping=keeping, announced=announced)

    radio = data.get("radio", {})
    offered = radio.get("offered", False)
    if not isinstance(offered, bool):
        raise ValueError("radio.offered must be true or false")
    machines = radio.get("machines", False)
    if not isinstance(machines, bool):
        raise ValueError("radio.machines must be true or false")
    texts = {name: radio.get(name, "") for name in ("socket", "pages", "stick", "remembered")}
    for name, text in texts.items():
        if not isinstance(text, str):
            raise ValueError(f"radio.{name} must be text")
    cfg.radio = RadioConfig(offered=offered, machines=machines, **texts)

    ha = data.get("homeassistant", {})
    ha_devices = ha.get("devices", False)
    if not isinstance(ha_devices, bool):
        raise ValueError("homeassistant.devices must be true or false")
    sidebar_marker = ha.get("sidebar_marker", "")
    if not isinstance(sidebar_marker, str):
        raise ValueError("homeassistant.sidebar_marker must be a path")
    integration_status = ha.get("integration_status", "")
    if not isinstance(integration_status, str):
        raise ValueError("homeassistant.integration_status must be a path")
    changed_marker = ha.get("changed_marker", "")
    if not isinstance(changed_marker, str):
        raise ValueError("homeassistant.changed_marker must be a path")
    cfg.homeassistant = HomeAssistantConfig(
        devices=ha_devices,
        sidebar_marker=sidebar_marker,
        integration_status=integration_status,
        changed_marker=changed_marker,
    )

    a = data.get("attacks", {})
    # Env override is explicit and uppercase so enabling attacks is deliberate.
    env_enabled = os.environ.get("ATTACKS_ENABLED")
    cfg.attacks = AttacksConfig(
        enabled=(env_enabled.lower() in ("1", "true", "yes"))
        if env_enabled is not None
        else bool(a.get("enabled", cfg.attacks.enabled)),
        audit_log=os.environ.get("AUDIT_LOG", a.get("audit_log", cfg.attacks.audit_log)),
    )

    lg = data.get("legal", {})
    env_region = os.environ.get("LEGAL_REGION", lg.get("region", cfg.legal.region))
    env_require = os.environ.get("REQUIRE_ACCEPTANCE")
    cfg.legal = LegalConfig(
        require_acceptance=(env_require.lower() in ("1", "true", "yes"))
        if env_require is not None
        else bool(lg.get("require_acceptance", cfg.legal.require_acceptance)),
        region=normalise_region(env_region),
        acceptance_log=os.environ.get(
            "ACCEPTANCE_LOG", lg.get("acceptance_log", cfg.legal.acceptance_log)
        ),
    )

    m = data.get("mqtt", {})
    cfg.mqtt = MqttConfig(
        connection=str(m.get("connection", cfg.mqtt.connection)),
        service_provider=m.get("service_provider") or None,
        host=os.environ.get("MQTT_HOST", m.get("host", cfg.mqtt.host)),
        port=int(os.environ.get("MQTT_PORT", m.get("port", cfg.mqtt.port))),
        username=os.environ.get("MQTT_USERNAME", m.get("username", cfg.mqtt.username)),
        password=os.environ.get("MQTT_PASSWORD", m.get("password", "")),
        tls=bool(m.get("tls", cfg.mqtt.tls)),
        ca_cert=os.environ.get("MQTT_CA_CERT", m.get("ca_cert")),
        client_cert=os.environ.get("MQTT_CLIENT_CERT", m.get("client_cert")),
        client_key=os.environ.get("MQTT_CLIENT_KEY", m.get("client_key")),
        tls_insecure=bool(m.get("tls_insecure", False)),
    )

    p = data.get("privacy", {})
    cfg.privacy = PrivacyConfig(
        mac_mode=MacMode(p.get("mac_mode", cfg.privacy.mac_mode.value)),
        mac_hash_key=_coerce_key(os.environ.get("MAC_HASH_KEY", p.get("mac_hash_key", ""))),
        min_rssi=int(p.get("min_rssi", cfg.privacy.min_rssi)),
        drop_randomised=bool(p.get("drop_randomised", cfg.privacy.drop_randomised)),
    )

    n = data.get("node", {})
    cfg.node = NodeConfig(
        node_id=os.environ.get("NODE_ID", n.get("node_id", cfg.node.node_id)),
        name=n.get("name", cfg.node.name),
        discovery_prefix=n.get("discovery_prefix", cfg.node.discovery_prefix),
        base_topic=n.get("base_topic", cfg.node.base_topic),
    )

    cfg.validate()
    return cfg
