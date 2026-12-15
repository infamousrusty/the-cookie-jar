"""Which broker the bridge may connect to, and what stops it when it may not.

A broker configuration the bridge cannot use is not a reason to stop the
bridge. It is a reason not to connect. The interface, Bluetooth control and
the log stay up, so the bridge can say what is wrong where the operator is
looking, instead of exiting before its own interface exists
(docs/architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md).

Every refusal is a :class:`Finding` with a stable code. The same finding is
written to the log, returned by the overview API and shown in the interface,
so there is one wording to keep right. Nothing here relaxes a check: with a
finding outstanding no connection is attempted and no credential is sent.

There are three ways to a broker, and this module is the only place that
decides between them:

``tls``
    The operator's broker, over TLS 1.2 or later with the chain and the host
    name verified. No setting produces a TLS connection without them.
``homeassistant``
    The broker the Home Assistant Supervisor announces, as announced: plain
    MQTT inside the host for the stock Mosquitto app. Plain text is derived
    from that entry and never configured; the provider is allow-listed; and
    every address the broker's name resolves to must be inside the host's
    internal network, checked on each connection attempt.
loopback
    The standalone bridge with ``tls = false``: a broker on this machine
    only. Any other host is a finding.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import ssl
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING

from . import supervisor
from .access import IpNetwork

if TYPE_CHECKING:
    from .config import BridgeConfig

NO_BROKER_ANNOUNCED = "MQTT-01"
NO_PROFILE_CHOSEN = "MQTT-02"
CA_MISSING = "MQTT-03"
CA_NOT_A_CERTIFICATE = "MQTT-04"
CLIENT_PAIR_INCOMPLETE = "MQTT-05"
CLIENT_FILE_MISSING = "MQTT-06"
CLIENT_PAIR_UNUSABLE = "MQTT-07"
VERIFICATION_DISABLED = "MQTT-08"
PLAINTEXT_NOT_LOCAL = "MQTT-09"
SERVICE_UNREADABLE = "MQTT-10"
PROVIDER_NOT_ACCEPTED = "MQTT-11"

PROFILE_TLS = "tls"
PROFILE_HOMEASSISTANT = "homeassistant"
PROFILE_LOOPBACK = "loopback"

# How well the connection is protected, as shown to the operator.
TIER_TLS_MUTUAL = "tls-mutual"
TIER_TLS = "tls"
TIER_LOCAL = "local"

# The Supervisor's internal network: every app, the Supervisor and Home
# Assistant Core sit on it, and nothing outside the host does. A Supervisor
# constant rather than a documented guarantee; if it ever changes, the
# homeassistant profile stops connecting, which is the safe direction.
HOST_INTERNAL_NETWORK: tuple[IpNetwork, ...] = (ipaddress.ip_network("172.30.32.0/23"),)
LOOPBACK: tuple[IpNetwork, ...] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)
# The provider accepted without being named: the official Mosquitto app.
OFFICIAL_PROVIDER = "core_mosquitto"


@dataclass(frozen=True)
class Finding:
    """One thing that stops the broker connection.

    ``problem`` says what was checked and what is wrong, naming the setting and
    its value. ``fix`` is the single action that resolves it. Neither ever
    holds a secret: settings named here are paths, names and switches.

    ``rechecked`` is true for a condition outside the bridge's own settings
    (no broker announced yet): it is looked at again on every connection
    attempt and clears by itself. The others need the setting corrected and a
    restart.
    """

    code: str
    problem: str
    fix: str
    rechecked: bool = False

    def as_dict(self) -> dict[str, str | bool]:
        return asdict(self)

    def line(self) -> str:
        """The finding on one line, for the log."""
        return f"[{self.code}] {self.problem}. {self.fix}"


class BrokerNotUsable(Exception):
    """The broker configuration cannot be used; carries the finding."""

    def __init__(self, finding: Finding):
        super().__init__(finding.line())
        self.finding = finding


class AddressNotAllowed(OSError):
    """A broker name resolved to an address the profile does not permit."""


@dataclass(frozen=True)
class Target:
    """A broker the bridge may connect to, and on what terms."""

    profile: str
    tier: str
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    # None for plain MQTT. Every context here verifies chain and host name.
    tls: ssl.SSLContext | None = field(repr=False)
    # Every address ``host`` resolves to must be inside one of these, on each
    # attempt. Empty means the profile does not confine the address (``tls``:
    # the certificate identifies the broker there).
    networks: tuple[IpNetwork, ...] = ()
    # True when the account is the Supervisor's shared service account, which
    # every app on the host can obtain.
    shared_account: bool = False
    provider: str = ""
    # Said in the log at every start.
    notes: tuple[str, ...] = ()


class _Wording:
    """Name settings and places the way this deployment's operator sees them.

    The add-on's options are ``mqtt_ca_cert``; the bridge's own configuration
    file calls the same setting ``mqtt.ca_cert``. Certificates for the add-on
    live in Home Assistant's ``/ssl`` folder.
    """

    def __init__(self, addon: bool):
        self.addon = addon

    def setting(self, dotted: str) -> str:
        return dotted.replace(".", "_") if self.addon else dotted

    @property
    def place(self) -> str:
        return "Home Assistant's /ssl folder" if self.addon else "a path this process can read"

    @property
    def where(self) -> str:
        """Where the app can read a certificate from, for a fix that names a path."""
        return (
            " (the app reads certificates from Home Assistant's /ssl folder)" if self.addon else ""
        )


def _no_passphrase() -> str:
    raise ValueError("the key is encrypted; a passphrase cannot be supplied")


def _tls_reason(err: BaseException) -> str:
    """The useful part of a TLS library error, on one line."""
    text = " ".join(str(getattr(err, "strerror", None) or err).split())
    return text or type(err).__name__


_ABSENT = "does not exist"


def _file_fault(path: str | None) -> str | None:
    """Why ``path`` cannot be read as a file, or ``None`` when it can."""
    if not path or not os.path.exists(path):
        return _ABSENT
    if not os.path.isfile(path):
        return "is not a file"
    if not os.access(path, os.R_OK):
        return "cannot be read by this process"
    return None


# -- addresses ----------------------------------------------------------------


def _inside(text: str, networks: tuple[IpNetwork, ...]) -> bool:
    try:
        address = ipaddress.ip_address(text.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address.version == network.version and address in network for network in networks)


def resolve_within(host: str, port: int, networks: tuple[IpNetwork, ...]) -> list[str]:
    """Resolve ``host`` and return its addresses, all inside ``networks``.

    Raises :class:`AddressNotAllowed` if the name resolves to nothing or if
    any one address is outside: a name with one address inside the host and
    one outside is not a broker inside the host. The caller connects to an
    address returned here, not to the name again, so what was checked is what
    is used. A name that does not resolve raises the resolver's own
    ``OSError``.
    """
    addresses: list[str] = []
    for *_, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        text = str(sockaddr[0])
        if text not in addresses:
            addresses.append(text)
    outside = [text for text in addresses if not _inside(text, networks)]
    if not addresses or outside:
        allowed = ", ".join(str(network) for network in networks)
        raise AddressNotAllowed(
            f"{host} resolves to {', '.join(outside) or 'no address'}, which is outside "
            f"{allowed}; not connecting and sending no credential"
        )
    return addresses


# -- the tls profile ----------------------------------------------------------


def _tls_context(cfg: BridgeConfig) -> ssl.SSLContext:
    """Build the verifying TLS context for the operator's broker, or say why not.

    Raises :class:`BrokerNotUsable` with the first finding. Chain and host
    name verification are always on in the context returned; there is no
    setting that produces one without them.
    """
    m = cfg.mqtt
    words = _Wording(cfg.addon)
    ca, cert, key = (
        words.setting("mqtt.ca_cert"),
        words.setting("mqtt.client_cert"),
        words.setting("mqtt.client_key"),
    )

    if m.tls_insecure:
        raise BrokerNotUsable(
            Finding(
                VERIFICATION_DISABLED,
                "mqtt.tls_insecure is set, which would turn off verification of "
                "the broker's certificate",
                f"Remove mqtt.tls_insecure and give the broker's CA certificate in {ca}",
            )
        )

    signer = "the CA certificate that signed the broker's certificate"
    problem = fix = ""
    if not m.ca_cert:
        problem = f"{ca} is not set, and the broker is only ever reached over verified TLS"
        fix = f"Set {ca} to the PEM file of {signer}{words.where}"
    else:
        fault = _file_fault(m.ca_cert)
        if fault == _ABSENT:
            problem = f"{ca} is {m.ca_cert}, which {fault}"
            fix = f"Put {signer} at {m.ca_cert}, or set {ca} to where it is{words.where}"
        elif fault:
            problem = f"{ca} is {m.ca_cert}, which {fault}"
            fix = f"Set {ca} to a file the bridge can read: the PEM file of {signer}{words.where}"
    if problem:
        raise BrokerNotUsable(Finding(CA_MISSING, problem, fix))
    try:
        ctx = ssl.create_default_context(cafile=m.ca_cert)
    except (OSError, ValueError) as err:  # ssl.SSLError is an OSError
        raise BrokerNotUsable(
            Finding(
                CA_NOT_A_CERTIFICATE,
                f"{ca} is {m.ca_cert}, which could not be loaded as a PEM CA "
                f"certificate ({_tls_reason(err)})",
                f"Set {ca} to the PEM file of the CA certificate that signed the "
                "broker's certificate",
            )
        ) from err
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2

    if bool(m.client_cert) != bool(m.client_key):
        # Half a pair used to be ignored, which left a node that was meant to
        # present a certificate connecting without one.
        raise BrokerNotUsable(
            Finding(
                CLIENT_PAIR_INCOMPLETE,
                f"{cert} and {key} must be set together, and only one of them is",
                "Set both for a broker that asks for client certificates, or clear both",
            )
        )
    if m.client_cert and m.client_key:
        for name, path in ((cert, m.client_cert), (key, m.client_key)):
            fault = _file_fault(path)
            if fault:
                raise BrokerNotUsable(
                    Finding(
                        CLIENT_FILE_MISSING,
                        f"{name} is {path}, which {fault}",
                        f"Put this node's certificate and key in {words.place}, or "
                        "clear both settings if the broker does not ask for client "
                        "certificates",
                    )
                )
        try:
            # A callable that fails keeps OpenSSL from asking a terminal for
            # the passphrase of an encrypted key.
            ctx.load_cert_chain(m.client_cert, m.client_key, password=_no_passphrase)
        except (OSError, ValueError) as err:
            raise BrokerNotUsable(
                Finding(
                    CLIENT_PAIR_UNUSABLE,
                    f"{cert} ({m.client_cert}) and {key} ({m.client_key}) could not "
                    "be loaded as a PEM certificate and its unencrypted key "
                    f"({_tls_reason(err)})",
                    "Supply the certificate with the key it was issued for, with no "
                    "passphrase on the key",
                )
            ) from err
    return ctx


def _tls_target(cfg: BridgeConfig, notes: tuple[str, ...] = ()) -> Target:
    m = cfg.mqtt
    ctx = _tls_context(cfg)
    return Target(
        profile=PROFILE_TLS,
        tier=TIER_TLS_MUTUAL if m.client_cert else TIER_TLS,
        host=m.host,
        port=m.port,
        username=m.username,
        password=m.password,
        tls=ctx,
        notes=notes,
    )


# -- the standalone bridge without TLS -----------------------------------------


def _loopback_target(cfg: BridgeConfig) -> Target:
    """``tls = false``: a broker on this machine, and nowhere else."""
    m = cfg.mqtt
    try:
        resolve_within(m.host, m.port, LOOPBACK)
    except OSError as err:
        reason = (
            str(err).split(";", 1)[0]
            if isinstance(err, AddressNotAllowed)
            else f"{m.host} could not be resolved"
        )
        raise BrokerNotUsable(
            Finding(
                PLAINTEXT_NOT_LOCAL,
                f"mqtt.tls is false and mqtt.host is not this machine ({reason}); "
                "plain MQTT is accepted for a loopback broker only",
                "Set mqtt.tls to true and give the broker's CA certificate in "
                "mqtt.ca_cert, or point mqtt.host at a broker on this machine "
                "(127.0.0.1 or localhost)",
            )
        ) from err
    return Target(
        profile=PROFILE_LOOPBACK,
        tier=TIER_LOCAL,
        host=m.host,
        port=m.port,
        username=m.username,
        password=m.password,
        tls=None,
        networks=LOOPBACK,
        notes=(
            "mqtt.tls is false: plain MQTT to a broker on this machine. Any "
            "process on this machine can read and alter it",
        ),
    )


# -- choosing -------------------------------------------------------------------


def static_target(cfg: BridgeConfig) -> Target | None:
    """The broker to use when the settings alone decide it.

    Returns ``None`` for the ``homeassistant`` profile, whose broker is read
    from the Supervisor on every connection attempt (:func:`announced_target`).
    Raises :class:`BrokerNotUsable` when the settings cannot be used.
    """
    m = cfg.mqtt
    words = _Wording(cfg.addon)
    connection = words.setting("mqtt.connection")
    if m.connection == PROFILE_HOMEASSISTANT:
        return None
    if m.connection == "ask":
        # An install that already has its CA certificate in place has chosen:
        # it keeps the strongest tier, so an upgrade that introduces this
        # option cannot cut a working TLS install off, and it never moves an
        # install to a weaker one.
        if m.tls and m.ca_cert and _file_fault(m.ca_cert) is None:
            return _tls_target(
                cfg,
                notes=(
                    f"{connection} is ask and {words.setting('mqtt.ca_cert')} names a "
                    f"certificate, so the tls profile is used. Set {connection} to tls "
                    "to make that choice explicit",
                ),
            )
        raise BrokerNotUsable(
            Finding(
                NO_PROFILE_CHOSEN,
                f"{connection} is ask: how to reach the MQTT broker has not been chosen yet",
                f"Set {connection} to homeassistant to use the broker app on this Home "
                "Assistant host with no certificates (plain MQTT that stays inside the "
                "host), or to tls for a broker with a certificate, on this host or "
                "another",
            )
        )
    if not m.tls:
        return _loopback_target(cfg)
    return _tls_target(cfg)


def announced_target(
    cfg: BridgeConfig,
    service: Callable[[], supervisor.MqttService],
) -> Target:
    """The broker the Supervisor announces now, if it may be used.

    Called before every connection attempt: the entry is removed while the
    broker app is stopped and written again, possibly changed, when it
    starts. Raises :class:`BrokerNotUsable`.
    """
    m = cfg.mqtt
    words = _Wording(cfg.addon)
    connection = words.setting("mqtt.connection")
    to_tls = f"set {connection} to tls and give a broker's address and CA certificate"
    try:
        entry = service()
    except supervisor.ServiceUnavailable as err:
        if err.reason == supervisor.NOT_ANNOUNCED:
            raise BrokerNotUsable(
                Finding(
                    NO_BROKER_ANNOUNCED,
                    f"{connection} is homeassistant, and no app on this host announces "
                    "an MQTT broker to the Supervisor",
                    "Install and start the Mosquitto broker app; this is checked again "
                    f"by itself. For a broker elsewhere, {to_tls}",
                    rechecked=True,
                )
            ) from err
        if err.reason == supervisor.NO_SUPERVISOR:
            raise BrokerNotUsable(
                Finding(
                    SERVICE_UNREADABLE,
                    f"{connection} is homeassistant, which only works in the Home "
                    "Assistant app: this bridge was given no Supervisor token",
                    f"{to_tls[0].upper()}{to_tls[1:]}",
                )
            ) from err
        what = {
            supervisor.FORBIDDEN: "the Supervisor refused to show it",
            supervisor.MALFORMED: "it is not a usable entry",
        }.get(err.reason, "the Supervisor did not answer")
        detail = f" ({err.detail})" if err.detail else ""
        raise BrokerNotUsable(
            Finding(
                SERVICE_UNREADABLE,
                f"the MQTT service entry could not be read: {what}{detail}",
                f"This is checked again by itself. If it stays, restart the app, or {to_tls}",
                rechecked=True,
            )
        ) from err

    accepted = m.service_provider or OFFICIAL_PROVIDER
    if entry.provider != accepted:
        provider = words.setting("mqtt.service_provider")
        raise BrokerNotUsable(
            Finding(
                PROVIDER_NOT_ACCEPTED,
                f"the MQTT broker on this host is announced by the app "
                f"{entry.provider}, and {provider} accepts {accepted} only",
                f"Set {provider} to {entry.provider} if that app is this host's "
                f"broker, or {to_tls}",
            )
        )

    # The node's own account when the operator gave one, else the account the
    # Supervisor hands to every app.
    own_account = bool(m.password)
    tls: ssl.SSLContext | None = None
    if entry.ssl:
        # Announced as TLS: verified like any other, against the operator's
        # CA certificate when one is in place, else the system trust store.
        usable = bool(m.ca_cert) and _file_fault(m.ca_cert) is None
        try:
            tls = ssl.create_default_context(cafile=m.ca_cert if usable else None)
        except (OSError, ValueError) as err:  # ssl.SSLError is an OSError
            ca = words.setting("mqtt.ca_cert")
            raise BrokerNotUsable(
                Finding(
                    CA_NOT_A_CERTIFICATE,
                    f"{ca} is {m.ca_cert}, which could not be loaded as a PEM CA "
                    f"certificate ({_tls_reason(err)})",
                    f"Set {ca} to the PEM file of the CA certificate that signed the "
                    "broker's certificate",
                )
            ) from err
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
    account = "its own account" if own_account else "the Supervisor's shared service account"
    transport = "TLS" if entry.ssl else "plain MQTT"
    return Target(
        profile=PROFILE_HOMEASSISTANT,
        tier=TIER_TLS if entry.ssl else TIER_LOCAL,
        host=entry.host,
        port=entry.port,
        username=m.username if own_account else entry.username,
        password=m.password if own_account else entry.password,
        tls=tls,
        networks=HOST_INTERNAL_NETWORK,
        shared_account=not own_account,
        provider=entry.provider,
        notes=(
            f"{connection} is homeassistant: {transport} to {entry.host}:{entry.port} "
            f"({entry.provider}) inside this host, with {account}. This connection "
            "is not protected from other apps on this host (docs/security.md)",
        )
        if not entry.ssl
        else (),
    )
