"""Validation helpers for persisted Biscuit wardrive saved searches."""

from __future__ import annotations

import math
from typing import Any


def normalise_saved_filters(filters: Any) -> dict[str, Any]:
    """Accept only supported, bounded filter fields; discard unknown input."""
    allowed = {
        "query": 100,
        "radio_type": 40,
        "detection_category": 40,
        "upload_id": 32,
        "review_status": 20,
        "since": 40,
        "until": 40,
    }
    result: dict[str, Any] = {}
    if not isinstance(filters, dict):
        return result
    for key, max_length in allowed.items():
        value = filters.get(key)
        if value is None:
            continue
        text = str(value).strip()[:max_length]
        if text:
            result[key] = text
    for key in ("min_rssi", "max_rssi"):
        value = filters.get(key)
        if value is None or value == "" or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if math.isfinite(number) and -200 <= number <= 100:
            result[key] = number
    if result.get("review_status") not in (
        None,
        "all",
        "new",
        "reviewed",
        "interesting",
        "ignored",
    ):
        result.pop("review_status", None)
    if result.get("since") and result.get("until") and result["since"] > result["until"]:
        result.pop("since", None)
        result.pop("until", None)
    if (
        result.get("min_rssi") is not None
        and result.get("max_rssi") is not None
        and result["min_rssi"] > result["max_rssi"]
    ):
        result.pop("min_rssi", None)
        result.pop("max_rssi", None)
    return result
