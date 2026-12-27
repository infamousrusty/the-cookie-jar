"""Device-identity handling with data minimisation built in.

A Bluetooth/Wi-Fi MAC plus RSSI (and, with a node's GPS, a location) can
identify a person's device and therefore is **personal data** under the UK GDPR
and the Data Protection Act 2018. This module provides the controls that let an
operator process observations without retaining raw identifiers where that is
not necessary for the stated purpose.

Modes (configure per deployment, see ``config.py``):

  * ``raw``        - publish the MAC as observed. Only lawful where you have a
                     basis to process it (e.g. your own estate / authorised
                     engagement) and have documented it.
  * ``hashed``     - publish a keyed BLAKE2b hash (HMAC-style) of the MAC. Lets
                     you count/track a device across sightings *within a
                     deployment* without storing the identifier itself. The key
                     is per-deployment and secret; rotate it to break
                     linkability. This is pseudonymisation, not anonymisation.
  * ``truncated``  - publish only the OUI (vendor prefix) and drop the device
                     portion. Useful for vendor-mix stats with low re-id risk.

Randomised/locally-administered MACs (the common privacy feature in modern
phones) are flagged so downstream logic does not treat them as stable.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from enum import StrEnum

# Shortest key HASHED mode accepts, and the size of a generated one.
MIN_KEY_BYTES = 16
GENERATED_KEY_BYTES = 32


# An address in a text, with separators or without.
_ADDRESS_IN_TEXT = re.compile(
    r"(?<![0-9A-Fa-f])"
    r"(?:[0-9A-Fa-f]{2}(?:[ :._-][0-9A-Fa-f]{2}){5,}"
    r"|[0-9A-Fa-f]{4}(?:[ :._-][0-9A-Fa-f]{4}){2}"
    r"|[0-9A-Fa-f]{12})"
    r"(?![0-9A-Fa-f])"
)
_ADDRESS = "(address)"
_MAX_WORDS = 64


class MacMode(StrEnum):
    RAW = "raw"
    HASHED = "hashed"
    TRUNCATED = "truncated"


def is_locally_administered(mac: str) -> bool:
    """True if the MAC is locally-administered (bit 1 of the first octet).

    Modern phones rotate locally-administered random MACs for privacy, so a
    True here means the identifier is almost certainly not stable.
    """
    try:
        first_octet = int(mac.split(":")[0], 16)
    except (ValueError, IndexError):
        return False
    return bool(first_octet & 0b10)


def oui(mac: str) -> str:
    """Return the 24-bit OUI (vendor prefix) portion only."""
    return ":".join(mac.upper().split(":")[:3])


def generate_key_hex() -> str:
    """A new random per-deployment key for HASHED mode, hex encoded."""
    return secrets.token_hex(GENERATED_KEY_BYTES)


def key_from_hex(value: object) -> bytes | None:
    """Decode a stored hex key; None if it is absent, malformed or too short.

    Strict on purpose: a stored key is something this project generated, so
    anything that is not hex of a usable length is treated as no key at all
    (the caller then creates one) and is never used as-is.
    """
    if not isinstance(value, str):
        return None
    try:
        key = bytes.fromhex(value)
    except ValueError:
        return None
    return key if len(key) >= MIN_KEY_BYTES else None


def pseudonymise(mac: str, mode: MacMode, key: bytes) -> str:
    """Transform a MAC according to the deployment's minimisation mode.

    ``key`` is required for HASHED mode and must be a secret, per-deployment
    value (>= ``MIN_KEY_BYTES``). It is the only thing that makes the hash non-reversible
    for an attacker who can brute-force the ~2^48 MAC space.
    """
    mac = mac.upper()
    if mode == MacMode.RAW:
        return mac
    if mode == MacMode.TRUNCATED:
        return oui(mac) + ":XX:XX:XX"
    if mode == MacMode.HASHED:
        if not key or len(key) < MIN_KEY_BYTES:
            raise ValueError(f"HASHED mode requires a secret key of >= {MIN_KEY_BYTES} bytes")
        # UTF-8 (not ASCII) so a malformed/hostile non-ASCII "MAC" from an
        # untrusted device hashes deterministically instead of raising.
        digest = hmac.new(key, mac.encode("utf-8"), hashlib.blake2b).hexdigest()
        return digest[:24]  # 96 bits of the digest is ample to avoid collisions
    raise ValueError(f"unknown MacMode: {mode!r}")


def without_addresses(text: str, own: str = "") -> str:
    """``text`` with every address in it replaced, whatever separates its digits.

    ``own`` is the address of the device that says it. That one is found also where
    other hexadecimal digits stand right beside it, which hides any other, and so are
    its last octets, two or more: many devices are called after those, and beside the
    vendor's part, which truncated mode shows, they would be most of it or all.
    """
    digits = own.replace(":", "").upper()
    said = "".join(ch for ch in text.upper() if ch in "0123456789ABCDEF")
    for end in (digits[start:] for start in (0, 2, 4, 6, 8)):  # the most of it first
        if end and end in said:
            text = re.sub(r"[\W_]*".join(end), _ADDRESS, text, flags=re.IGNORECASE)
    return _ADDRESS_IN_TEXT.sub(_ADDRESS, text)


def device_words(text: str) -> str:
    """What a device says went wrong, for an administrator to read.

    It is the device's own text and can name what the device was talking to. Its
    addresses are taken out here; a network's name cannot be told from any other
    word. So it is shown to an administrator and goes nowhere else: not to an
    entity, a broker or a log.
    """
    printable = "".join(ch for ch in text if ch.isprintable())
    return without_addresses(printable).strip()[:_MAX_WORDS]
