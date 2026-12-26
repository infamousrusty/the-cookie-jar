"""Credential registry, per-source quotas, and export privacy transforms.

Only one-way SHA-256 digests of high-entropy bearer tokens are persisted. Raw
credentials are accepted at configuration time and never written to Store,
logs, upload metadata, or database rows.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import time
from collections import deque
from typing import Any

MIN_TOKEN_LENGTH = 32
MAX_SOURCE_NAME_LENGTH = 64
DEFAULT_SOURCE_QUOTA_PER_HOUR = 60
MAX_SOURCE_QUOTA_PER_HOUR = 10000
MAX_SOURCE_COUNT = 100
# The format of the stored registry (``as_store_data``).
STORE_VERSION = 1


def valid_token(token: str) -> bool:
    """Validate bearer token syntax without logging or retaining the secret."""
    return (
        isinstance(token, str)
        and MIN_TOKEN_LENGTH <= len(token) <= 512
        and re.fullmatch(r"[A-Za-z0-9._~+/-]{32,512}=*", token) is not None
    )


# Floor for accepting a token into the registry (review finding S6). The
# syntax check above admits ``"a" * 32``; these reject that class of input.
GENERATED_TOKEN_BYTES = 32
MIN_TOKEN_DISTINCT_CHARACTERS = 10
MIN_TOKEN_ENTROPY_BITS = 100.0


def token_is_strong(token: str) -> bool:
    """Reject trivially weak tokens: few distinct characters or low entropy.

    The estimate is the Shannon entropy of the token's own character
    distribution times its length. It is a floor against repeated or padded
    input, not a proof of randomness: a patterned string with a varied alphabet
    passes. The real control is that tokens are generated here
    (``generate_token``) and never chosen by an operator.
    """
    if not valid_token(token):
        return False
    body = token.rstrip("=")
    counts: dict[str, int] = {}
    for character in body:
        counts[character] = counts.get(character, 0) + 1
    if len(counts) < MIN_TOKEN_DISTINCT_CHARACTERS:
        return False
    length = len(body)
    bits = -sum(count * math.log2(count / length) for count in counts.values())
    return bits >= MIN_TOKEN_ENTROPY_BITS


def generate_token() -> str:
    """Return a new bearer token: 256 bits from the OS CSPRNG, URL-safe."""
    while True:
        token = secrets.token_urlsafe(GENERATED_TOKEN_BYTES)
        # A CSPRNG output failing the floor is astronomically unlikely; the
        # loop only guarantees the registry never refuses its own token.
        if token_is_strong(token):
            return token


def token_digest(token: str) -> str:
    """Return a one-way digest; callers must enforce valid_token first."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class SourceTokenRegistry:
    """Manage token hashes and independent sliding-window quotas per endpoint."""

    def __init__(self, saved: dict[str, Any] | None = None) -> None:
        saved = saved if isinstance(saved, dict) else {}
        raw_sources = saved.get("sources", {})
        self.sources: dict[str, dict[str, Any]] = {}
        if isinstance(raw_sources, dict):
            for source_id, source in raw_sources.items():
                if not isinstance(source, dict):
                    continue
                digest = source.get("token_hash")
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    continue
                self.sources[str(source_id)] = {
                    "name": str(source.get("name") or "Wardrive endpoint")[:MAX_SOURCE_NAME_LENGTH],
                    "token_hash": digest,
                    "enabled": bool(source.get("enabled", True)),
                    "quota_per_hour": self._normalise_quota(
                        source.get("quota_per_hour", DEFAULT_SOURCE_QUOTA_PER_HOUR)
                    ),
                }
        self._request_times: dict[str, deque[float]] = {}
        saved_windows = saved.get("quota_windows", {})
        if isinstance(saved_windows, dict):
            now = time.time()
            for source_id, values in saved_windows.items():
                if source_id not in self.sources or not isinstance(values, list):
                    continue
                accepted: deque[float] = deque()
                for value in values:
                    try:
                        timestamp = float(value)
                    except (TypeError, ValueError):
                        continue
                    if now - 3600.0 < timestamp <= now + 60.0:
                        accepted.append(timestamp)
                self._request_times[source_id] = accepted

    @staticmethod
    def _normalise_quota(value: Any) -> int:
        try:
            quota = int(value)
        except (TypeError, ValueError):
            quota = DEFAULT_SOURCE_QUOTA_PER_HOUR
        return min(max(quota, 1), MAX_SOURCE_QUOTA_PER_HOUR)

    def as_store_data(self) -> dict[str, Any]:
        """Return a serialisable object containing hashes, never plaintext tokens."""
        now = time.time()
        windows = {
            source_id: [stamp for stamp in timestamps if stamp > now - 3600.0]
            for source_id, timestamps in self._request_times.items()
            if source_id in self.sources
        }
        return {
            "schema_version": STORE_VERSION,
            "sources": {key: dict(value) for key, value in self.sources.items()},
            "quota_windows": windows,
        }

    def add_source(
        self, name: str, token: str, quota_per_hour: int = DEFAULT_SOURCE_QUOTA_PER_HOUR
    ) -> str:
        if not valid_token(token):
            raise ValueError("invalid_token")
        if not token_is_strong(token):
            raise ValueError("weak_token")
        if len(self.sources) >= MAX_SOURCE_COUNT:
            raise ValueError("maximum_sources")
        digest = token_digest(token)
        if any(
            hmac.compare_digest(digest, source["token_hash"]) for source in self.sources.values()
        ):
            raise ValueError("duplicate_token")
        source_id = secrets.token_hex(8)
        clean_name = (
            " ".join(str(name).strip().split())[:MAX_SOURCE_NAME_LENGTH] or "Wardrive endpoint"
        )
        self.sources[source_id] = {
            "name": clean_name,
            "token_hash": digest,
            "enabled": True,
            "quota_per_hour": self._normalise_quota(quota_per_hour),
        }
        return source_id

    def rotate_source(self, source_id: str, token: str, quota_per_hour: int | None = None) -> None:
        if source_id not in self.sources:
            raise ValueError("source_not_found")
        if not valid_token(token):
            raise ValueError("invalid_token")
        if not token_is_strong(token):
            raise ValueError("weak_token")
        digest = token_digest(token)
        if any(
            key != source_id and hmac.compare_digest(digest, source["token_hash"])
            for key, source in self.sources.items()
        ):
            raise ValueError("duplicate_token")
        source = self.sources[source_id]
        source["token_hash"] = digest
        source["enabled"] = True
        if quota_per_hour is not None:
            source["quota_per_hour"] = self._normalise_quota(quota_per_hour)

    def set_source_quota(self, source_id: str, quota_per_hour: int) -> None:
        """Update one source's independent rolling-hour upload quota."""
        if source_id not in self.sources:
            raise ValueError("source_not_found")
        self.sources[source_id]["quota_per_hour"] = self._normalise_quota(quota_per_hour)

    def set_source_enabled(self, source_id: str, enabled: bool) -> None:
        """Suspend or resume one source without discarding its identity."""
        if source_id not in self.sources:
            raise ValueError("source_not_found")
        self.sources[source_id]["enabled"] = bool(enabled)

    def remove_source(self, source_id: str, *, allow_last: bool = False) -> None:
        """Revoke a source.

        ``allow_last`` lets a caller for which an empty registry is a valid
        state (the add-on's ingest listener: no nodes, every upload refused)
        revoke the only credential. Without it the last source is kept.
        """
        if source_id not in self.sources:
            raise ValueError("source_not_found")
        if len(self.sources) <= 1 and not allow_last:
            raise ValueError("last_source")
        del self.sources[source_id]
        self._request_times.pop(source_id, None)

    def authenticate(self, token: str) -> dict[str, Any] | None:
        """Find an enabled source using constant-time digest comparisons."""
        if not valid_token(token):
            return None
        digest = token_digest(token)
        match: tuple[str, dict[str, Any]] | None = None
        # Do not return early: comparison work is independent of the matching index.
        for source_id, source in self.sources.items():
            equal = hmac.compare_digest(digest, source["token_hash"])
            if equal and source.get("enabled", True):
                match = (source_id, source)
        if match is None:
            return None
        source_id, source = match
        return {
            "source_id": source_id,
            "name": source["name"],
            "quota_per_hour": source["quota_per_hour"],
        }

    def quota_retry_after(self, source_id: str, now: float | None = None) -> int | None:
        """Check a source window without consuming quota."""
        source = self.sources.get(source_id)
        if not source or not source.get("enabled", True):
            return 3600
        current = time.time() if now is None else float(now)
        requests = self._request_times.setdefault(source_id, deque())
        cutoff = current - 3600.0
        while requests and requests[0] <= cutoff:
            requests.popleft()
        quota = self._normalise_quota(source.get("quota_per_hour"))
        if len(requests) >= quota:
            return max(1, math.ceil(3600.0 - (current - requests[0])))
        return None

    def consume_quota(self, source_id: str, now: float | None = None) -> int | None:
        """Consume one authenticated upload attempt; return Retry-After when over quota."""
        current = time.time() if now is None else float(now)
        retry_after = self.quota_retry_after(source_id, current)
        if retry_after is not None:
            return retry_after
        self._request_times.setdefault(source_id, deque()).append(current)
        return None

    def list_sources(self) -> list[dict[str, Any]]:
        """Expose source administration metadata without credential hashes."""
        return [
            {
                "source_id": source_id,
                "name": source["name"],
                "enabled": bool(source.get("enabled", True)),
                "quota_per_hour": int(source["quota_per_hour"]),
            }
            for source_id, source in self.sources.items()
        ]


# Coarsest coordinate precision used by the share-safe profile. Two decimal
# places is roughly 1.1 km of latitude; see the residual-risk note below.
SHARE_SAFE_COORDINATE_PRECISION = 2
REDACTED = "REDACTED"
# A radio's address. ``vendor_prefix`` is its first 24 to 36 bits; the vendor's
# name, which says as much to a reader, stays.
_ADDRESS_FIELDS = ("mac", "node_mac", "vendor_prefix")
# What names one mobile mast or sector. Public lists turn these into the mast's
# position, which would undo the rounding of the row's own. ``pci`` is reused
# every few cells, but beside a rounded position it names one of them.
_CELL_FIELDS = ("lac", "tac", "cell_id", "enodeb_id", "nci", "pci")


def apply_export_privacy(
    items: list[dict[str, Any]],
    *,
    redact_macs: bool = False,
    redact_cells: bool = False,
    coordinate_precision: int | None = None,
    suppress_ssids: bool = False,
    drop_notes: bool = False,
) -> list[dict[str, Any]]:
    """Return export copies with optional privacy transforms applied.

    Transforms (all opt-in, applied to copies so evidence is never mutated):
    MAC/node-MAC redaction, mobile cell identity redaction, SSID suppression
    (SSIDs frequently contain personal names), analyst-note dropping, and GPS
    coordinate rounding, which drops the altitude: on a slope it narrows a
    rounded position again. See ``share_safe_export_privacy`` for the combined
    share profile.
    """
    if coordinate_precision is not None and not 0 <= int(coordinate_precision) <= 8:
        raise ValueError("invalid_coordinate_precision")
    result: list[dict[str, Any]] = []
    for item in items:
        row = dict(item)
        hidden = (_ADDRESS_FIELDS if redact_macs else ()) + (_CELL_FIELDS if redact_cells else ())
        for field in hidden:
            if row.get(field) not in (None, ""):
                row[field] = REDACTED
        if suppress_ssids:
            value = row.get("ssid")
            if isinstance(value, str) and value:
                row["ssid"] = REDACTED
        if drop_notes and row.get("note") not in (None, ""):
            row["note"] = None
        if coordinate_precision is not None:
            for field in ("latitude", "longitude"):
                value = row.get(field)
                if value is not None:
                    row[field] = round(float(value), int(coordinate_precision))
            if row.get("altitude") is not None:
                row["altitude"] = None
        result.append(row)
    return result


def share_safe_export_privacy(
    items: list[dict[str, Any]],
    *,
    coordinate_precision: int = SHARE_SAFE_COORDINATE_PRECISION,
) -> list[dict[str, Any]]:
    """Apply the combined share-safe profile (review finding S9).

    Redacts MACs and mobile cell identities, suppresses SSIDs, drops analyst
    notes and altitude and coarsens coordinates. This REDUCES but does not
    eliminate re-identification risk: even at two decimal places a GPS track
    can localise an address, and a unique movement pattern can be
    re-identified. It is not anonymisation under UK GDPR; treat a share-safe
    export as still-personal data unless an operator has confirmed otherwise
    for their context.
    """
    return apply_export_privacy(
        items,
        redact_macs=True,
        redact_cells=True,
        suppress_ssids=True,
        drop_notes=True,
        coordinate_precision=coordinate_precision,
    )
