"""How the broker is reached."""

from __future__ import annotations

import re
import ssl
from collections.abc import Mapping
from pathlib import Path
from typing import Final, NamedTuple

from ..runtime import ConfigError

#: A name or an address. What is wrong here would only fail much later, and without a word
#: that helps.
_HOST: Final = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|[0-9A-Fa-f:.]{2,45}")
#: No sign that has a meaning in a topic, and no beginning that brokers keep for themselves.
_PREFIX: Final = re.compile(r"[A-Za-z0-9_-]{1,40}(?:/[A-Za-z0-9_-]{1,40}){0,3}")
_FOLDER: Final = "/etc/sdr-mqtt"
_LONGEST_PASSWORD: Final = 1024


class Settings(NamedTuple):
    """Read once at the start."""

    host: str
    port: int
    prefix: str
    #: Nothing if the broker is spoken to without encryption.
    trust: ssl.SSLContext | None
    user: str | None
    password: str | None

    @classmethod
    def read(cls, environment: Mapping[str, str]) -> Settings:
        host = environment.get("SDR_MQTT_HOST", "")
        if not _HOST.fullmatch(host):
            raise ConfigError("SDR_MQTT_HOST is not the name or the address of a broker")
        prefix = environment.get("SDR_MQTT_PREFIX") or "cookie-jar-sdr"
        if not _PREFIX.fullmatch(prefix):
            raise ConfigError("SDR_MQTT_PREFIX is not one to four words with a / between them")
        how = environment.get("SDR_MQTT_TLS") or "on"
        if how not in ("on", "off"):
            raise ConfigError("SDR_MQTT_TLS is not one of on, off")
        folder = Path(environment.get("SDR_MQTT_DIR") or _FOLDER)
        port = environment.get("SDR_MQTT_PORT") or ("8883" if how == "on" else "1883")
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) < 65_536:
            raise ConfigError("SDR_MQTT_PORT is not a port")
        user = environment.get("SDR_MQTT_USER") or None
        return cls(
            host=host,
            port=int(port),
            prefix=prefix,
            trust=_trust(folder / "ca.pem") if how == "on" else None,
            user=user,
            password=None if user is None else _password(folder / "password"),
        )


def _trust(authority: Path) -> ssl.SSLContext:
    """With an authority of one's own no other one counts. Without it, the public ones do."""
    try:
        own = authority.read_text(encoding="ascii") if authority.exists() else None
        trust = ssl.create_default_context(cadata=own)
    except (OSError, UnicodeDecodeError, ssl.SSLError):
        raise ConfigError(f"{authority} cannot be read as a certificate") from None
    trust.minimum_version = ssl.TLSVersion.TLSv1_2
    return trust


def _password(file: Path) -> str:
    """The first line of the file. It is never a setting, because those can be seen from
    outside of the container."""
    try:
        with file.open(encoding="utf-8") as there:
            password = there.readline(_LONGEST_PASSWORD + 1).rstrip("\r\n")
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"{file} cannot be read; it holds the password of the broker") from None
    if not 0 < len(password) <= _LONGEST_PASSWORD:
        raise ConfigError(f"{file} holds no password")
    return password
