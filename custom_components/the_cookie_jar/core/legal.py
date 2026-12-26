"""First-run legal interlock: regional terms registry + acceptance records.

This module is the pure-logic core of the project's **first-run legal
acknowledgement** — the first of the three interlocks that gate offensive
countermeasures (the other two being the ``attacks_enabled`` master switch and
the per-invocation confirmation; see ``commands.py``).

It holds no I/O. It provides:

  * the registry of region-appropriate terms-of-use variants, each versioned and
    anchored to the SHA-256 of its canonical text (``TERMS`` / ``canonical_text``);
  * region normalisation from a country/locale code (``normalise_region``);
  * the acceptance-record format and a **tamper-evident hash chain** so a
    file-backed ledger of acceptances can be verified for integrity
    (``AcceptanceRecord``, ``chain_entry``, ``verify_chain``); and
  * the check a caller uses to decide whether a device has a valid, current
    acceptance on record (``is_accepted``).

Because it is pure and shared, both runtimes (the add-on/bridge and the Home
Assistant custom integration) enforce exactly the same acceptance semantics.
The terms *text* lives in ``legal/terms/<region>/v<N>.md``; the SHA-256 anchors
below bind an acceptance to the exact bytes that were shown. Edit a published
terms file and its hash stops matching — the text is then refused, by design.

NOTE: The wording in ``legal/terms/`` is a template, not vetted legal advice.
See ``legal/terms/README.md``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass

# Bump when the *format or semantics* of an acceptance record change (not when
# the terms wording changes — that is the per-region terms version).
INTERLOCK_VERSION = "1"

# Genesis link for the acceptance hash chain.
GENESIS_HASH = "0" * 64


# --------------------------------------------------------------------------
# Canonical hashing of terms text
# --------------------------------------------------------------------------


def canonical_text(text: str) -> str:
    """Normalise terms text for stable hashing.

    Line endings are normalised to ``\\n``, trailing whitespace is stripped per
    line, and the result ends with exactly one newline. This makes the hash
    stable across editors/OSes while still binding to the substantive wording.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body = "\n".join(line.rstrip() for line in lines).rstrip("\n")
    return body + "\n"


def text_sha256(text: str) -> str:
    """SHA-256 (hex) of the canonicalised terms text."""
    return hashlib.sha256(canonical_text(text).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# Region registry
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class TermsVariant:
    region: str  # region code (key into REGIONS / TERMS)
    version: int  # immutable, numbered terms version
    title: str  # human title shown to the user
    effective_date: str  # ISO date this version was published
    sha256: str  # canonical-text hash anchor of legal/terms/<region>/v<version>.md
    relpath: str  # repo-relative path to the canonical text file


# Supported regions in display order. ``international`` is the fallback and MUST
# be present. Add a region by creating legal/terms/<code>/v1.md, adding it here
# and to TERMS, mapping country codes in normalise_region(), then re-syncing the
# vendored core (scripts/sync_core.sh).
REGIONS: dict[str, str] = {
    "uk_eu": "United Kingdom & EU/EEA",
    "us": "United States",
    "international": "International / other",
}

# Current published terms per region. When wording changes, add a new v<N>.md,
# bump ``version`` and ``sha256`` here, and keep older acceptances verifiable via
# their recorded version+hash.
TERMS: dict[str, TermsVariant] = {
    "uk_eu": TermsVariant(
        region="uk_eu",
        version=1,
        title="Offensive countermeasures — UK & EU/EEA terms of use",
        effective_date="2026-12-13",
        sha256="5c6cd28fb54ee96be380984b3da29ac292262ede06b11249e8e547b935d7bfd6",
        relpath="legal/terms/uk_eu/v1.md",
    ),
    "us": TermsVariant(
        region="us",
        version=1,
        title="Offensive countermeasures — US terms of use",
        effective_date="2026-12-13",
        sha256="dd164738177360e75b8a685f8778f910f965dee714e945d3a2c852d0926d510e",
        relpath="legal/terms/us/v1.md",
    ),
    "international": TermsVariant(
        region="international",
        version=1,
        title="Offensive countermeasures — international terms of use",
        effective_date="2026-12-13",
        sha256="19cf6178fcdb0ba350afd916ad7e7454143aae527d7605837f1780ed9f26af22",
        relpath="legal/terms/international/v1.md",
    ),
}

FALLBACK_REGION = "international"

# Country codes (ISO 3166-1 alpha-2) that map to the uk_eu region: the UK plus
# EU and EEA member states.
_UK_EU_COUNTRIES = frozenset(
    {
        "GB",
        "UK",
        "IE",
        # EU
        "AT",
        "BE",
        "BG",
        "HR",
        "CY",
        "CZ",
        "DK",
        "EE",
        "FI",
        "FR",
        "DE",
        "GR",
        "HU",
        "IT",
        "LV",
        "LT",
        "LU",
        "MT",
        "NL",
        "PL",
        "PT",
        "RO",
        "SK",
        "SI",
        "ES",
        "SE",
        # EEA (non-EU)
        "IS",
        "LI",
        "NO",
    }
)

# Country codes (ISO 3166-1 alpha-2) that map to the us region.
_US_COUNTRIES = frozenset({"US"})


def normalise_region(value: str | None) -> str:
    """Map a region code, country code, or locale to a supported region.

    Accepts a direct region key (``uk_eu``/``us``/``international``), an ISO
    country code (``GB``, ``US``, ``DE``...), or a locale (``en_GB``/``en-US``).
    Anything unrecognised maps to the ``international`` fallback.
    """
    if not value:
        return FALLBACK_REGION
    raw = value.strip()
    if raw.lower() in REGIONS:
        return raw.lower()
    token = raw.upper().replace("-", "_")
    if "_" in token:
        token = token.split("_")[-1]  # locale -> country part
    if token in _UK_EU_COUNTRIES:
        return "uk_eu"
    if token in _US_COUNTRIES:
        return "us"
    return FALLBACK_REGION


def variant_for(region: str) -> TermsVariant:
    """Return the current terms variant for a region (fallback if unknown)."""
    return TERMS.get(region, TERMS[FALLBACK_REGION])


def current_version(region: str) -> int:
    return variant_for(region).version


# --------------------------------------------------------------------------
# Acceptance records + tamper-evident chain
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class AcceptanceRecord:
    """One person's first-run acceptance of the terms for one device.

    ``device_id`` identifies the device the acceptance is bound to (the Biscuit
    BLE address in the HA integration; the bridge ``node_id`` in the add-on).
    ``accepted_by`` is who accepted (a name/role, and an HA user id where known).
    """

    device_id: str
    region: str
    terms_version: int
    terms_sha256: str
    accepted_by: str
    accepted_at: str  # ISO 8601 UTC
    source: str = ""  # "ha_integration" | "bridge_cli" | ...
    interlock_version: str = INTERLOCK_VERSION

    def core_dict(self) -> dict:
        """The signed/chained content, with a stable set of keys."""
        return {
            "device_id": self.device_id,
            "region": self.region,
            "terms_version": int(self.terms_version),
            "terms_sha256": self.terms_sha256,
            "accepted_by": self.accepted_by,
            "accepted_at": self.accepted_at,
            "source": self.source,
            "interlock_version": self.interlock_version,
        }


def compute_record_hash(core: dict, prev_hash: str) -> str:
    """Hash of a record's canonical JSON linked to the previous record's hash."""
    payload = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256((payload + "|" + prev_hash).encode("utf-8")).hexdigest()


def chain_entry(record: AcceptanceRecord, prev_hash: str) -> dict:
    """Build a ledger entry: the record's core fields plus chain hashes."""
    core = record.core_dict()
    record_hash = compute_record_hash(core, prev_hash)
    return {**core, "prev_hash": prev_hash, "record_hash": record_hash}


def _core_of(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k not in ("prev_hash", "record_hash")}


def verify_chain(entries: Sequence[dict]) -> bool:
    """True if the ledger is an unbroken, untampered hash chain from genesis.

    Any reordering, insertion, deletion, or field edit breaks a link and returns
    False — the property that makes the ledger tamper-evident. So does an entry
    that is not a JSON object at all: a ledger is read from a file anyone with
    access to the host can damage, and "cannot tell" must mean "not intact".
    """
    prev = GENESIS_HASH
    for entry in entries:
        if not isinstance(entry, dict):
            return False
        if entry.get("prev_hash") != prev:
            return False
        expected = compute_record_hash(_core_of(entry), prev)
        if entry.get("record_hash") != expected:
            return False
        prev = entry["record_hash"]
    return True


def last_hash(entries: Sequence[dict]) -> str:
    """The hash to link the next appended entry to (genesis if empty)."""
    if not entries:
        return GENESIS_HASH
    return str(entries[-1].get("record_hash", GENESIS_HASH))


def is_accepted(
    entries: Sequence[dict],
    device_id: str,
    region: str,
    *,
    version: int | None = None,
    require_hash_match: bool = True,
) -> bool:
    """True if ``entries`` contains a valid acceptance for this device+region.

    By default the acceptance must match the region's *current* terms version
    and the anchored text hash, so that bumping the terms re-triggers first-run
    acceptance. Pass ``version`` to check a specific version instead.
    """
    want_version = current_version(region) if version is None else int(version)
    anchor = TERMS.get(region)
    for entry in entries:
        if entry.get("device_id") != device_id:
            continue
        if entry.get("region") != region:
            continue
        # Compared as it is stored. Coercing here would raise on a value that
        # is not a number, and would accept "1" or 1.9 as version 1.
        recorded = entry.get("terms_version")
        if isinstance(recorded, bool) or not isinstance(recorded, int):
            continue
        if recorded != want_version:
            continue
        if require_hash_match and anchor is not None and entry.get("terms_sha256") != anchor.sha256:
            continue
        return True
    return False
