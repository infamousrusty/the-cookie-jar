"""Canonical, transport-neutral observation model for Biscuit wardrive data."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class CanonicalObservation:
    """A validated observation independent of its source export format.

    ``raw_json`` always retains the source record. Derived fields may be rebuilt
    from it during a later, resumable migration.
    """

    upload_id: str
    source_row: int
    timestamp: str | None
    radio_type: str
    detection_category: str
    technology: str
    classification_confidence: float
    classification_rule_id: str
    classification_evidence: str
    vendor_name: str | None
    vendor_prefix: str | None
    vendor_registry: str | None
    address_flags: str
    bluetooth_company_id: str | None
    bluetooth_company_name: str | None
    service_uuid_names: str
    mcc: str | None
    mnc: str | None
    lac: str | None
    tac: str | None
    cell_id: str | None
    enodeb_id: str | None
    nci: str | None
    pci: int | None
    band: str | None
    network_generation: str | None
    rsrp: float | None
    rsrq: float | None
    sinr: float | None
    mac: str | None
    ssid: str | None
    auth_mode: str | None
    channel: int | None
    frequency: int | None
    rssi: float | None
    latitude: float | None
    longitude: float | None
    altitude: float | None
    accuracy: float | None
    rcois: str | None
    manufacturer_id: str | None
    service_uuids: str | None
    manufacturer_data: str | None
    service_data: str | None
    advertising_data: str | None
    address_type: str | None
    source_collection: str | None
    node_mac: str | None
    serial: str | None
    method: str | None
    signature_code: str | None
    signature_profile: str | None
    sf_flags: int | None
    spam_hint: int | None
    record_type: str | None
    raw_json: str

    def as_storage_dict(self) -> dict[str, Any]:
        """Return a mutable mapping suitable for sqlite named parameters."""
        return asdict(self)
