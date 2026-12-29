"""Explainable, offline classification rules for canonical observations."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .lookup_lists import product_of
from .models import as_label

_LOGGER = logging.getLogger(__name__)
MAX_RULE_FILE_BYTES = 1024 * 1024
SHIPPED_RULES = Path(__file__).parent / "data" / "classification_rules.json"


@dataclass(frozen=True, slots=True)
class Classification:
    technology: str
    category: str
    confidence: float
    rule_id: str
    evidence: tuple[str, ...]


def _value(row: dict[str, Any], field: str) -> Any:
    wanted = field.casefold()
    for key, value in row.items():
        if str(key).casefold() == wanted:
            return value
    return None


def load_rules(path: Path | None = None) -> list[dict[str, Any]]:
    """Load a constrained JSON ruleset. Invalid rules fail closed and are skipped."""
    if path is None:
        return []
    rules_path = Path(path)
    try:
        if not rules_path.is_file():
            return []
        if rules_path.stat().st_size > MAX_RULE_FILE_BYTES:
            _LOGGER.warning("Skipping oversized classification rules file: %s", rules_path.name)
            return []
        payload = json.loads(rules_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as err:
        _LOGGER.warning("Unable to load classification rules file %s: %s", rules_path.name, err)
        return []
    return normalise_rules(payload)


def normalise_rules(payload: Any) -> list[dict[str, Any]]:
    """Validate rule objects from either a local file or cached remote list."""
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return []
    rules: list[dict[str, Any]] = []
    for item in payload.get("rules", []):
        if not isinstance(item, dict):
            continue
        rule_id, category = item.get("id"), item.get("category")
        matches = item.get("match")
        if not isinstance(rule_id, str) or not rule_id or len(rule_id) > 80:
            continue
        if not isinstance(category, str) or not category or len(category) > 80:
            continue
        if not isinstance(matches, list) or not matches or len(matches) > 20:
            continue
        valid = all(
            isinstance(match, dict)
            and isinstance(match.get("field"), str)
            and match.get("operator") in {"equals", "contains", "prefix", "present"}
            and (match.get("operator") == "present" or isinstance(match.get("value"), str))
            for match in matches
        )
        if valid:
            # As it is stored and asked for, so that the list of rules shows no other name.
            its = {name: value for name, value in item.items() if name not in ("brand", "model")}
            rules.append(
                {**its, **product_of(item), "category": as_label(category, "UNCLASSIFIED")}
            )
    return rules


@lru_cache(maxsize=1)
def _shipped() -> frozenset[tuple[str, str]]:
    return frozenset((rule["id"], rule["category"]) for rule in load_rules(SHIPPED_RULES))


def is_shipped(rule_id: Any, category: Any) -> bool:
    """Whether this package itself says so, and no list of somebody's own.

    Such a list can have a rule for one device, and the name of whose it is.
    """
    rule = str(rule_id or "")
    return not rule or rule.startswith("builtin.") or (rule, category) in _shipped()


def _matches(row: dict[str, Any], conditions: list[dict[str, Any]]) -> tuple[bool, list[str]]:
    evidence: list[str] = []
    for condition in conditions:
        raw = _value(row, condition["field"])
        operator = condition["operator"]
        expected = str(condition.get("value", ""))
        actual = "" if raw is None else str(raw)
        if operator == "present":
            matched = bool(actual.strip())
        elif operator == "equals":
            matched = actual.strip().casefold() == expected.casefold()
        elif operator == "contains":
            matched = expected.casefold() in actual.casefold()
        else:
            matched = actual.casefold().startswith(expected.casefold())
        if not matched:
            return False, []
        evidence.append(f"{condition['field']}:{operator}")
    return True, evidence


def classify(
    row: dict[str, Any],
    technology: str,
    base_category: str,
    rules: list[dict[str, Any]] | None = None,
) -> Classification:
    """Return technology and detection class independently with traceable evidence."""
    tech = (technology or "UNKNOWN").upper()
    base = (base_category or "UNCLASSIFIED").upper()
    if base != "UNCLASSIFIED":
        return Classification(
            tech,
            base,
            0.96,
            "builtin.signature-taxonomy",
            ("known-signature-or-explicit-category",),
        )
    for rule in rules or []:
        rule_tech = str(rule.get("technology", "ANY")).upper()
        if rule_tech not in {"ANY", tech}:
            continue
        matched, evidence = _matches(row, rule["match"])
        if matched:
            try:
                confidence = max(0.0, min(1.0, float(rule.get("confidence", 0.5))))
            except (TypeError, ValueError):
                confidence = 0.5
            return Classification(
                tech, rule["category"], confidence, str(rule["id"]), tuple(evidence)
            )
    # Conservative technology-level fallback. It categorises the observation type,
    # not a physical make/model or threat identity.
    fallback = {
        "WIFI": ("WIFI_ACCESS_POINT", 0.58, "builtin.wifi-transport"),
        "BLUETOOTH": ("BLE_DEVICE", 0.45, "builtin.ble-transport"),
        "BLE": ("BLE_DEVICE", 0.45, "builtin.ble-transport"),
        "CELLULAR": ("CELLULAR_CELL", 0.50, "builtin.cellular-transport"),
        "ZIGBEE": ("ZIGBEE_DEVICE", 0.40, "builtin.zigbee-transport"),
        "THREAD": ("THREAD_DEVICE", 0.40, "builtin.thread-transport"),
        "LORA": ("LORA_DEVICE", 0.40, "builtin.lora-transport"),
        "ADS_B": ("ADS_B_TRANSPONDER", 0.45, "builtin.adsb-transport"),
        "ISM": ("ISM_SENSOR", 0.40, "builtin.ism-transport"),
        "AIS": ("SHIP", 0.45, "builtin.ais-transport"),
        "APRS": ("AMATEUR_STATION", 0.45, "builtin.aprs-transport"),
    }
    if tech in fallback:
        category, confidence, rule_id = fallback[tech]
        return Classification(tech, category, confidence, rule_id, (f"radio_type:{tech}",))
    return Classification(
        tech, "UNCLASSIFIED", 0.0, "builtin.no-match", ("no-defensible-category-match",)
    )
