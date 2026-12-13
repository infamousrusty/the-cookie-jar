"""Privacy-conscious Home Assistant detection event payloads."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any


def build_device_event_payload(
    record: dict[str, Any],
    *,
    source_id: str | None = None,
    source_name: str | None = None,
    include_identifiers: bool = False,
) -> dict[str, Any]:
    """Build a bounded first-seen event; exclude location, SSID and raw payloads."""
    technology = str(record.get("technology") or "UNKNOWN")[:40]
    mac = str(record.get("mac") or "")[:200]
    identity = hashlib.sha256(f"{technology}:{mac.lower()}".encode()).hexdigest()[:20]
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
