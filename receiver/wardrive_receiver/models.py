"""Canonical, transport-neutral observation model for Biscuit wardrive data."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any
from unicodedata import normalize

# The name of a radio, a technology or a category, as the index holds it and as a filter
# asks for it. The bridge has the same rule (``biscuit_bridge/receiver_data.py``).
LABEL = re.compile(r"[A-Z0-9_+-]{1,40}")
# A label is made of the first characters of a text: one can stand for eighteen others.
_LONGEST_READ = 1024


# A time outside these years is a clock that was never set, or no time at all.
FIRST_YEAR, END_YEAR = 1990, 2100


def as_address(text: str) -> str:
    """An address as a device is asked for by it: short, and with nothing that does not show."""
    text = text.strip()[:64]
    if text.isprintable():
        return text
    return "".join(char if char.isprintable() else "\ufffd" for char in text)


# The ways in which programs write the 48 bits of an address: with colons or hyphens, with
# neither, or as some network equipment does, in three groups.
_48_BITS = re.compile(
    r"[0-9A-Fa-f]{2}(?:([:-])[0-9A-Fa-f]{2})(?:\1[0-9A-Fa-f]{2}){4}"
    r"|[0-9A-Fa-f]{12}|[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2}"
)


def as_device_address(text: str) -> str:
    """The same for the address of a device, which has one form here however it was written.

    A device is known again by it, and a network that asks not to be mapped is left out with
    every record of its address.
    """
    text = as_address(text)
    if not _48_BITS.fullmatch(text):
        return text
    digits = re.sub(r"[:.-]", "", text)
    return ":".join(digits[at : at + 2] for at in range(0, 12, 2))


def as_label(text: str, otherwise: str) -> str:
    """A name from an upload or a list of rules, in the form that ``LABEL`` allows."""
    text = normalize("NFKD", text.strip()[:_LONGEST_READ])
    text = re.sub(r"[\u0300-\u036f]", "", text)  # letters without accents
    return re.sub(r"[^A-Z0-9_+-]", "_", text.strip().upper()).strip("_")[:40] or otherwise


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
