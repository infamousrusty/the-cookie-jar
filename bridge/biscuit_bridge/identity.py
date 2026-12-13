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
from enum import StrEnum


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


def pseudonymise(mac: str, mode: MacMode, key: bytes) -> str:
    """Transform a MAC according to the deployment's minimisation mode.

    ``key`` is required for HASHED mode and must be a secret, per-deployment
    value (>= 16 bytes). It is the only thing that makes the hash non-reversible
    for an attacker who can brute-force the ~2^48 MAC space.
    """
    mac = mac.upper()
    if mode == MacMode.RAW:
        return mac
    if mode == MacMode.TRUNCATED:
        return oui(mac) + ":XX:XX:XX"
    if mode == MacMode.HASHED:
        if not key or len(key) < 16:
            raise ValueError("HASHED mode requires a secret key of >= 16 bytes")
        # UTF-8 (not ASCII) so a malformed/hostile non-ASCII "MAC" from an
        # untrusted device hashes deterministically instead of raising.
        digest = hmac.new(key, mac.encode("utf-8"), hashlib.blake2b).hexdigest()
        return digest[:24]  # 96 bits of the digest is ample to avoid collisions
    raise ValueError(f"unknown MacMode: {mode!r}")
