"""Validation helpers for optional, administrator-managed enrichment lookup lists."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

MAX_LOOKUP_LISTS = 16
MAX_LOOKUP_ITEMS = 50_000
MAX_LOOKUP_URL_LENGTH = 2048
MAX_LOOKUP_NAME_LENGTH = 64
MAX_LOOKUP_BYTES = 4 * 1024 * 1024
TRUSTED_LOOKUP_HOSTS = frozenset(
    {"github.com", "raw.githubusercontent.com", "gist.githubusercontent.com"}
)
LOOKUP_KINDS = frozenset(
    {
        "ieee_oui",
        "bluetooth_company_ids",
        "bluetooth_service_uuids",
        "classification_rules",
    }
)


def normalise_lookup_url(value: Any) -> str:
    """Allow only direct HTTPS JSON from vetted GitHub raw-content hosts."""
    raw = str(value or "").strip()
    if not raw or len(raw) > MAX_LOOKUP_URL_LENGTH:
        raise ValueError("invalid_lookup_url")
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 443}
        or host not in TRUSTED_LOOKUP_HOSTS
        or parsed.fragment
    ):
        raise ValueError("invalid_lookup_url")
    if not parsed.path or any(char.isspace() for char in raw):
        raise ValueError("invalid_lookup_url")
    path = parsed.path
    if host == "github.com":
        parts = [part for part in path.split("/") if part]
        if len(parts) < 5 or parts[2] != "raw":
            raise ValueError("invalid_lookup_url")
        owner, repository = parts[0], parts[1]
        raw_parts = parts[3:]
        if len(raw_parts) >= 3 and raw_parts[0] == "refs" and raw_parts[1] in {"heads", "tags"}:
            raw_parts = raw_parts[2:]
        if len(raw_parts) < 2:
            raise ValueError("invalid_lookup_url")
        path = "/" + "/".join([owner, repository, *raw_parts])
        host = "raw.githubusercontent.com"
    return urlunsplit(("https", host, path, parsed.query, ""))


def normalise_expected_sha256(value: Any) -> str:
    """Return a lowercase content pin, or "" when none was given."""
    digest = str(value or "").strip().lower()
    if not digest:
        return ""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid_lookup_sha256")
    return digest


def require_pin(expected_sha256: Any, *, allow_unpinned: bool = False) -> str:
    """The content pin of a remote list, which it must have (review finding S8).

    A list fetched from somebody else's repository decides how new
    observations are labelled. Without a pin, whoever controls that
    repository can change the labels at the next refresh and nothing here
    would notice. ``allow_unpinned`` is the administrator's explicit, per-list
    decision to accept that; it is never the default.
    """
    digest = normalise_expected_sha256(expected_sha256)
    if not digest and not allow_unpinned:
        raise ValueError("lookup_pin_required")
    return digest


def verify_document(payload: bytes, expected_sha256: str) -> str:
    """Digest fetched bytes before they are parsed and hold them to the pin."""
    digest = document_sha256(payload)
    if expected_sha256 and not hmac.compare_digest(digest, expected_sha256):
        raise ValueError("lookup_pin_mismatch")
    return digest


def _text(value: Any, limit: int) -> str:
    result = str(value or "").strip()
    return result[:limit]


def _normalise_oui(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    prefix = re.sub(r"[^0-9A-Fa-f]", "", _text(item.get("prefix"), 18)).upper()
    try:
        bits = int(item.get("bits") or len(prefix) * 4)
    except (TypeError, ValueError):
        return None
    vendor = _text(item.get("vendor"), 160)
    if (
        not prefix
        or not vendor
        or not prefix.isascii()
        or not 24 <= bits <= 36
        or bits > len(prefix) * 4
    ):
        return None
    return {
        "prefix": prefix,
        "bits": str(bits),
        "vendor": vendor,
        "registry": _text(item.get("registry") or "Custom lookup", 80),
        "updated_at": _text(item.get("updated_at"), 40),
    }


def _normalise_company(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    raw = _text(item.get("company_id"), 12)
    try:
        identifier = int(raw, 16) if raw.lower().startswith("0x") else int(raw, 10)
    except ValueError:
        return None
    name = _text(item.get("name"), 160)
    if not name or not 0 <= identifier <= 0xFFFF:
        return None
    return {
        "company_id": f"{identifier:04X}",
        "name": name,
        "registry": _text(item.get("registry") or "Custom lookup", 80),
        "updated_at": _text(item.get("updated_at"), 40),
    }


def _normalise_service(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    uuid = re.sub(r"[^0-9A-Fa-f]", "", _text(item.get("uuid"), 40)).upper()
    name = _text(item.get("name"), 160)
    if not uuid or not name:
        return None
    return {
        "uuid": uuid,
        "name": name,
        "registry": _text(item.get("registry") or "Custom lookup", 80),
        "updated_at": _text(item.get("updated_at"), 40),
    }


def _normalise_rule(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    rule_id = _text(item.get("id"), 80)
    category = _text(item.get("category"), 80)
    technology = _text(item.get("technology") or "ANY", 40).upper()
    if not rule_id or not category or not re.fullmatch(r"[A-Z0-9_+-]+", technology):
        return None
    try:
        confidence = float(item.get("confidence", 0.5))
    except (TypeError, ValueError):
        return None
    matches = item.get("match")
    if not isinstance(matches, list) or not 1 <= len(matches) <= 20:
        return None
    clean_matches: list[dict[str, str]] = []
    for match in matches:
        if not isinstance(match, dict):
            return None
        field = _text(match.get("field"), 80)
        operator = _text(match.get("operator"), 16)
        if not field or operator not in {"equals", "contains", "prefix", "present"}:
            return None
        cleaned = {"field": field, "operator": operator}
        if operator != "present":
            value = _text(match.get("value"), 256)
            if not value:
                return None
            cleaned["value"] = value
        clean_matches.append(cleaned)
    return {
        "id": rule_id,
        "technology": technology,
        "category": category.upper(),
        "confidence": max(0.0, min(1.0, confidence)),
        **product_of(item),
        "match": clean_matches,
    }


def product_of(rule: dict[str, Any]) -> dict[str, str]:
    """The brand and the model that a rule says a device is of, if it does."""
    said = {name: rule.get(name) for name in ("brand", "model")}
    return {
        name: value.strip()[:80]
        for name, value in said.items()
        if isinstance(value, str) and value.strip() and value.isprintable()
    }


def normalise_lookup_payload(kind: Any, payload: Any) -> list[dict[str, Any]]:
    """Validate a versioned JSON document and return safe entries only."""
    clean_kind = str(kind or "").strip()
    if clean_kind not in LOOKUP_KINDS:
        raise ValueError("invalid_lookup_payload")
    if clean_kind == "ieee_oui" and isinstance(payload, list):
        if not payload or len(payload) % 3 or len(payload) // 3 > MAX_LOOKUP_ITEMS:
            raise ValueError("invalid_lookup_payload")
        items = []
        for offset in range(0, len(payload), 3):
            raw_prefix, raw_bits, vendor = payload[offset : offset + 3]
            prefix = re.sub(r"[^0-9A-Fa-f]", "", _text(raw_prefix, 18)).upper()
            if not prefix or prefix == "0" or len(prefix) > 12:
                continue
            try:
                bits = int(raw_bits)
            except (TypeError, ValueError):
                continue
            if not 24 <= bits <= 36 or bits % 4:
                continue
            items.append(
                {
                    "prefix": prefix.zfill(12),
                    "bits": bits,
                    "vendor": vendor,
                    "registry": "jow-/oui-database",
                }
            )
    else:
        if not isinstance(payload, dict):
            raise ValueError("invalid_lookup_payload")
        if payload.get("schema_version") != 1 or payload.get("kind") != clean_kind:
            raise ValueError("invalid_lookup_payload")
        raw = payload.get("rules" if clean_kind == "classification_rules" else "items")
        items = raw if isinstance(raw, list) else []
    if not isinstance(items, list) or not items or len(items) > MAX_LOOKUP_ITEMS:
        raise ValueError("invalid_lookup_payload")
    normaliser = {
        "ieee_oui": _normalise_oui,
        "bluetooth_company_ids": _normalise_company,
        "bluetooth_service_uuids": _normalise_service,
        "classification_rules": _normalise_rule,
    }[clean_kind]
    result = [normaliser(item) for item in items]
    entries = [item for item in result if item is not None]
    if not entries:
        raise ValueError("invalid_lookup_payload")
    return entries


def document_sha256(payload: bytes) -> str:
    """Digest remote bytes before parsing, so the content pin can be enforced."""
    return hashlib.sha256(payload).hexdigest()


def default_lookup_lists() -> list[dict[str, Any]]:
    """Describe shipped offline lists without exposing or fetching remote URLs."""
    return [
        {
            "id": "built-in-ieee-oui",
            "name": "Built-in IEEE OUI assignments",
            "kind": "ieee_oui",
            "origin": "built_in",
            "enabled": True,
            "status": "offline",
        },
        {
            "id": "built-in-bluetooth-company-ids",
            "name": "Built-in Bluetooth company identifiers",
            "kind": "bluetooth_company_ids",
            "origin": "built_in",
            "enabled": True,
            "status": "offline",
        },
        {
            "id": "built-in-bluetooth-service-uuids",
            "name": "Built-in Bluetooth service UUIDs",
            "kind": "bluetooth_service_uuids",
            "origin": "built_in",
            "enabled": True,
            "status": "offline",
        },
        {
            "id": "built-in-classification-rules",
            "name": "Built-in conservative classification rules",
            "kind": "classification_rules",
            "origin": "built_in",
            "enabled": True,
            "status": "offline",
        },
    ]


def load_persisted_lists(value: Any) -> list[dict[str, Any]]:
    """Fail closed while loading cached remote list entries from a store.

    A list is loaded only if it is pinned and its cached content is what was
    pinned, or if it carries the administrator's explicit ``allow_unpinned``.
    Anything else is dropped, like any other entry that does not validate.
    """
    raw_items = value.get("items") if isinstance(value, dict) else None
    if not isinstance(raw_items, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict) or len(result) >= MAX_LOOKUP_LISTS:
            continue
        try:
            kind = str(item.get("kind") or "")
            entries = normalise_lookup_payload(
                kind,
                {
                    "schema_version": 1,
                    "kind": kind,
                    "rules" if kind == "classification_rules" else "items": item.get("entries"),
                },
            )
            record_id = str(item.get("id") or "")
            if not re.fullmatch(r"[0-9a-f]{32}", record_id):
                continue
            # ``is True``: a truthy string from a hand-edited store is not consent.
            allow_unpinned = item.get("allow_unpinned") is True
            expected = require_pin(item.get("expected_sha256"), allow_unpinned=allow_unpinned)
            cached = normalise_expected_sha256(item.get("sha256"))
            if expected and not hmac.compare_digest(cached, expected):
                # The cached entries are not the document that was pinned.
                continue
            result.append(
                {
                    "id": record_id,
                    "name": _text(item.get("name"), MAX_LOOKUP_NAME_LENGTH) or "Remote lookup",
                    "kind": kind,
                    "url": normalise_lookup_url(item.get("url")),
                    "expected_sha256": expected,
                    "allow_unpinned": allow_unpinned,
                    "enabled": bool(item.get("enabled", True)),
                    "entries": entries,
                    "etag": _text(item.get("etag"), 512),
                    "last_modified": _text(item.get("last_modified"), 128),
                    "sha256": cached,
                    "refreshed_at": _text(item.get("refreshed_at"), 40),
                }
            )
        except ValueError:
            continue
    return result


def public_lookup_list(item: dict[str, Any]) -> dict[str, Any]:
    """Expose list metadata to the UI without returning the cached enrichment rows."""
    return {
        "id": item["id"],
        "name": item["name"],
        "kind": item["kind"],
        "origin": "remote",
        "enabled": bool(item.get("enabled", True)),
        "url": item["url"],
        "expected_sha256": item.get("expected_sha256", ""),
        "pinned": bool(item.get("expected_sha256")),
        "sha256": item.get("sha256", ""),
        "refreshed_at": item.get("refreshed_at", ""),
        "entry_count": len(item.get("entries", [])),
        "status": "ready" if item.get("entries") else "not_refreshed",
    }
