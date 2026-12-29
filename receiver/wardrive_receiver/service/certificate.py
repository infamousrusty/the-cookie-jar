"""What a sender has to know about the certificate that this receiver shows.

The app makes its own certificate, so that nobody has to have one (ADR-0091). No authority
stands behind it. A sender trusts it because the administrator gave it the fingerprint, and
then trusts nothing else: that is a stronger check than the one of a website, and it needs
no name.

Two fingerprints, because programs ask for different ones: of the whole certificate
(``sha256``), and of its public key (``key_sha256``, what ``curl --pinnedpubkey`` takes).
"""

from __future__ import annotations

import base64
import hashlib
import ssl
from pathlib import Path
from typing import Any

_LONGEST = 64 * 1024
_BEGIN, _END = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
_SEQUENCE, _VERSION = 0x30, 0xA0


def _element(der: bytes, at: int) -> tuple[int, int, int]:
    """One element of DER: its tag, where its content begins, and where it ends."""
    tag, length, at = der[at], der[at + 1], at + 2
    if length & 0x80:
        size = length & 0x7F
        length, at = int.from_bytes(der[at : at + size]), at + size
    if at + length > len(der):
        raise ValueError("the certificate is cut short")
    return tag, at, at + length


def public_key(der: bytes) -> bytes:
    """The public key of a certificate as it stands in there (SubjectPublicKeyInfo)."""
    try:
        _, at, _ = _element(der, 0)
        _, at, end = _element(der, at)
        if der[at] == _VERSION:
            at = _element(der, at)[2]
        # Serial number, algorithm, issuer, validity, subject; then the key.
        for _ in range(5):
            at = _element(der, at)[2]
        tag, _, after = _element(der, at)
    except IndexError:
        raise ValueError("the certificate is cut short") from None
    if tag != _SEQUENCE or after > end:
        raise ValueError("the certificate has no public key where one belongs")
    return der[at:after]


def first_certificate(path: Path) -> str:
    """The first certificate of a PEM file, the one that belongs to the key."""
    with path.open(encoding="ascii", errors="replace") as handle:
        text = handle.read(_LONGEST)
    begin = text.find(_BEGIN)
    end = text.find(_END, begin)
    if begin < 0 or end < 0:
        raise ValueError("there is no certificate in the file")
    return text[begin : end + len(_END)] + "\n"


def describe(path: Path | None, kind: str) -> dict[str, Any] | None:
    """For the status. Nothing where there is no certificate, or none that can be read."""
    if path is None:
        return None
    try:
        pem = first_certificate(path)
        der = ssl.PEM_cert_to_DER_cert(pem)
        key = hashlib.sha256(public_key(der)).digest()
    except (OSError, ValueError):
        return None
    return {
        "kind": kind,
        "sha256": hashlib.sha256(der).hexdigest(),
        "key_sha256": base64.b64encode(key).decode("ascii"),
        # It is no secret: everybody who connects gets it.
        "pem": pem,
    }
