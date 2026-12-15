"""Set-up findings: what stops the broker connection, and the one fix for each.

A broker configuration the bridge cannot use is not a reason to stop the
bridge. It is a reason not to connect. The interface, Bluetooth control and
the log stay up, so the bridge can say what is wrong where the operator is
looking, instead of exiting before its own interface exists
(docs/architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md,
"Guided first run").

Every refusal is a :class:`Finding` with a stable code. The same finding is
written to the log, returned by the overview API and shown on the Overview
page, so there is one wording to keep right. Nothing here relaxes a check:
with a finding outstanding no connection is attempted and no credential is
sent.

Codes ``MQTT-01`` and ``MQTT-02`` are reserved for the connection profiles
(no broker announced, no profile chosen).
"""

from __future__ import annotations

import os
import ssl
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import BridgeConfig

CA_MISSING = "MQTT-03"
CA_NOT_A_CERTIFICATE = "MQTT-04"
CLIENT_PAIR_INCOMPLETE = "MQTT-05"
CLIENT_FILE_MISSING = "MQTT-06"
CLIENT_PAIR_UNUSABLE = "MQTT-07"
VERIFICATION_DISABLED = "MQTT-08"


@dataclass(frozen=True)
class Finding:
    """One thing that stops the broker connection.

    ``problem`` says what was checked and what is wrong, naming the setting and
    its value. ``fix`` is the single action that resolves it. Neither ever
    holds a secret: settings named here are paths and switches.
    """

    code: str
    problem: str
    fix: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)

    def line(self) -> str:
        """The finding on one line, for the log."""
        return f"[{self.code}] {self.problem}. {self.fix}"


class BrokerNotUsable(Exception):
    """The broker configuration cannot be used; carries the finding."""

    def __init__(self, finding: Finding):
        super().__init__(finding.line())
        self.finding = finding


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


def broker_tls_context(cfg: BridgeConfig) -> ssl.SSLContext:
    """Build the verifying TLS context for the broker, or say why not.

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
