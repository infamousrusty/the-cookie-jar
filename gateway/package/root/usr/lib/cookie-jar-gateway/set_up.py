#!/usr/bin/python3 -I
"""Take over ``cookie-jar/setup.toml`` from the start partition.

The image holds no key, no password and no address, because everybody downloads the
same one. The owner says in this file who may sign in and from where. It is read as a
whole or not at all, and is gone from the partition once it has been taken over.

Whoever can write to the start partition has the disk in their hands and could change
anything on it, so the file is accepted at every start. That is also the way back in
after a key was lost.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

BOOT: Final = Path("/efi/cookie-jar")
ETC: Final = Path("/etc")
ZONES: Final = Path("/usr/share/zoneinfo")

#: The exit code for a file with a mistake in it. The unit does not count it as a failure.
REFUSED: Final = 3
LARGEST: Final = 64 * 1024
MOST_KEYS: Final = 16
MOST_NETWORKS: Final = 16
FIELDS: Final = frozenset({"hostname", "timezone", "ssh_keys", "management"})

KEY_TYPES: Final = frozenset(
    {
        "ssh-ed25519",
        "sk-ssh-ed25519@openssh.com",
        "ecdsa-sha2-nistp256",
        "ecdsa-sha2-nistp384",
        "ecdsa-sha2-nistp521",
        "sk-ecdsa-sha2-nistp256@openssh.com",
        "ssh-rsa",
    }
)
#: 3072 bits, in bytes.
SHORTEST_RSA: Final = 384

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class SetupError(Exception):
    """What is wrong with the file, in words for its author."""


@dataclass(frozen=True, slots=True)
class Settings:
    ssh_keys: tuple[str, ...]
    management: tuple[Network, ...]
    hostname: str | None = None
    timezone: str | None = None


def _texts(table: dict[str, Any], name: str, most: int) -> list[str]:
    value = table.get(name)
    if not isinstance(value, list) or not value:
        raise SetupError(f"{name}: a list with at least one entry is needed")
    if len(value) > most:
        raise SetupError(f"{name}: {most} entries at the most")
    if not all(isinstance(entry, str) for entry in value):
        raise SetupError(f"{name}: every entry has to be a text in quotation marks")
    return value


def _fields(raw: bytes) -> list[bytes]:
    """The parts of a public key, each after its length (RFC 4253, 6.6). Empty if damaged."""
    fields = []
    while raw:
        size = int.from_bytes(raw[:4], "big")
        if len(raw) < 4 + size:
            return []
        fields.append(raw[4 : 4 + size])
        raw = raw[4 + size :]
    return fields


def read_key(text: str) -> str:
    """One public key, without the options that ``authorized_keys`` allows before it."""
    parts = text.split()
    if len(parts) < 2 or parts[0] not in KEY_TYPES:
        if "PRIVATE KEY" in text:
            raise SetupError(
                "ssh_keys: this is a PRIVATE key. Make a new pair, because this one has been"
                " written to the start partition, and use the file that ends in .pub"
            )
        raise SetupError("ssh_keys: an entry has to begin with its type, such as ssh-ed25519")
    kind, body = parts[0], parts[1]
    try:
        raw = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        raise SetupError(f"ssh_keys: the {kind} key is damaged or not complete") from None
    fields = _fields(raw)
    if len(fields) < 2 or fields[0] != kind.encode() or not all(fields):
        raise SetupError(f"ssh_keys: the {kind} key is damaged or not complete")
    if "ssh-ed25519" in kind and len(fields[1]) != 32:
        raise SetupError(f"ssh_keys: the {kind} key is damaged or not complete")
    if kind == "ssh-rsa" and len(fields[-1]) < SHORTEST_RSA:
        raise SetupError("ssh_keys: an RSA key needs 3072 bits or more; ssh-ed25519 is better")
    comment = re.sub(r"[^A-Za-z0-9@._+-]", "_", "_".join(parts[2:]))[:64]
    return f"{kind} {body} {comment}".rstrip()


def read_network(text: str) -> Network:
    """The network, or the single address, that may reach SSH."""
    if "%" in text:
        raise SetupError("management: leave out % and the name of the network card")
    try:
        network = ipaddress.ip_network(text.strip())
    except ValueError as error:
        raise SetupError(f"management: {error}") from None
    if network.version == 4:
        shortest = 8 if network.is_private else 24
    else:
        shortest = 10 if network.is_link_local else 48
    if network.prefixlen < shortest or network.is_multicast or network.is_unspecified:
        raise SetupError(
            f"management: {network} is too wide. Name the network that you work from,"
            " such as 192.168.10.0/24"
        )
    return network


def read(text: str, zones: Path = ZONES) -> Settings:
    try:
        table = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise SetupError(f"the file is not valid TOML: {error}") from None
    if unknown := sorted(set(table) - FIELDS):
        raise SetupError(f"unknown setting: {', '.join(unknown)}"[:200])

    hostname = table.get("hostname")
    if hostname is not None and not (
        isinstance(hostname, str) and re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?", hostname)
    ):
        raise SetupError("hostname: small letters, digits and - only, 63 at the most")

    timezone = table.get("timezone")
    if timezone is not None and not (
        isinstance(timezone, str)
        and re.fullmatch(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}", timezone)
        and (zones / timezone).is_file()
    ):
        raise SetupError("timezone: a name such as Europe/London is needed")

    return Settings(
        ssh_keys=tuple(read_key(key) for key in _texts(table, "ssh_keys", MOST_KEYS)),
        management=tuple(read_network(n) for n in _texts(table, "management", MOST_NETWORKS)),
        hostname=hostname,
        timezone=timezone,
    )


def firewall_sets(networks: tuple[Network, ...]) -> str:
    """The lines that let these networks reach SSH, for the firewall to include."""
    lines = ["# Written by the set-up from setup.toml. Do not edit: use a new setup.toml."]
    for version in (4, 6):
        members = [str(n) for n in networks if n.version == version]
        if members:
            joined = ", ".join(members)
            lines.append(f"add element inet cookie_jar management{version} {{ {joined} }}")
    return "\n".join(lines) + "\n"


def _prepare(path: Path, text: str) -> Path:
    """The new file beside the old one, safely on the disk but not in its place."""
    path.parent.mkdir(mode=0o755, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(text)
        os.fchmod(file.fileno(), 0o644)
        file.flush()
        os.fsync(file.fileno())
    return Path(name)


def apply(settings: Settings, etc: Path = ETC, zones: Path = ZONES) -> None:
    """Write everything first and put it in place after that, so a full disk changes nothing."""
    ours = etc / "cookie-jar-gateway"
    texts = {
        ours / "management.nft": firewall_sets(settings.management),
        ours / "authorized_keys": "".join(f"{key}\n" for key in settings.ssh_keys),
    }
    if settings.hostname:
        texts[etc / "hostname"] = f"{settings.hostname}\n"
    ready: list[tuple[Path, Path]] = []
    try:
        for path, text in texts.items():
            ready.append((_prepare(path, text), path))
        if settings.timezone:
            link = etc / ".localtime.new"
            link.unlink(missing_ok=True)
            link.symlink_to(zones / settings.timezone)
            ready.append((link, etc / "localtime"))
        for new, path in ready:
            os.replace(new, path)
    finally:
        for new, _ in ready:
            new.unlink(missing_ok=True)
        for left in (*ours.glob(".*.*"), *etc.glob(".hostname.*")):
            left.unlink()


def main(boot: Path = BOOT, etc: Path = ETC, zones: Path = ZONES) -> int:
    source, problem = boot / "setup.toml", boot / "setup-error.txt"
    try:
        if source.is_symlink() or not source.is_file():
            raise SetupError("setup.toml is not a file")
        if source.stat().st_size > LARGEST:
            raise SetupError("setup.toml is too large")
        # Editors on Windows put a mark before the text.
        settings = read(source.read_text(encoding="utf-8-sig"), zones)
        apply(settings, etc, zones)
    except UnicodeDecodeError:
        return refuse(problem, "setup.toml is not a UTF-8 text", REFUSED)
    except SetupError as error:
        return refuse(problem, str(error), REFUSED)
    except OSError as error:
        return refuse(problem, f"The gateway could not write its settings: {error.strerror}", 1)
    source.unlink()
    problem.unlink(missing_ok=True)
    print(f"took over {len(settings.ssh_keys)} key(s), {len(settings.management)} network(s)")
    return 0


def refuse(problem: Path, message: str, code: int) -> int:
    print(f"setup.toml was not taken over: {message}", file=sys.stderr)
    problem.write_text(
        f"Nothing was changed.\r\n\r\n{message}\r\n\r\nCorrect setup.toml and start again.\r\n",
        encoding="utf-8",
    )
    return code


if __name__ == "__main__":
    sys.exit(main())
