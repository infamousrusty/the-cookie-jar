"""Privacy-conscious Home Assistant detection event payloads."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any

# Width of the emitted device key, in hex characters (80 bits). With HMAC under
# a per-install secret this is collision- and enumeration-resistant regardless
# of the small MAC space; the width is kept for consumer compatibility.
DEVICE_KEY_HEX_LEN = 20


def derive_device_key(secret: bytes, technology: str, mac: str) -> str:
    """Pseudonymous, per-install device key (review finding S4).

    Uses HMAC-SHA256 keyed with an install-local secret rather than a plain
    SHA-256 digest. The plain digest was reversible by brute-forcing the small
    MAC space; keying with a secret the attacker does not hold makes the key a
    true pseudonym, stable within one install but opaque across installs and in
    exported events, recorder history and backups.
    """
    if not secret:
        raise ValueError("device_key_secret must be a non-empty per-install secret")
    message = f"{technology}:{mac.lower()}".encode()
    return hmac.new(secret, message, hashlib.sha256).hexdigest()[:DEVICE_KEY_HEX_LEN]


def build_device_event_payload(
    record: dict[str, Any],
    *,
    device_key_secret: bytes,
    source_id: str | None = None,
    source_name: str | None = None,
    include_identifiers: bool = False,
) -> dict[str, Any]:
    """Build a bounded first-seen event; exclude location, SSID and raw payloads."""
    technology = str(record.get("technology") or "UNKNOWN")[:40]
    mac = str(record.get("mac") or "")[:200]
    identity = derive_device_key(device_key_secret, technology, mac)
    payload: dict[str, Any] = {
        "action": "device_detected",
        "device_key": identity,
        "technology": technology,
        "radio_type": str(record.get("radio_type") or "UNKNOWN")[:40],
        "detection_category": str(record.get("detection_category") or "UNCLASSIFIED")[:40],
        "vendor_name": str(record.get("vendor_name") or "")[:120] or None,
        "timestamp": str(record.get("timestamp") or datetime.now(UTC).isoformat())[:40],
        "rssi": record.get("rssi"),
        "source_name": str(source_name or "")[:64] or None,
    }
    if include_identifiers and mac:
        payload["mac"] = mac
    if source_id:
        payload["source_id"] = str(source_id)[:64]
    return payload
