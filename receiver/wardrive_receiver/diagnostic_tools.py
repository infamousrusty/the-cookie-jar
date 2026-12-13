"""Sanitisation helpers for bounded Home Assistant diagnostic log excerpts."""
from __future__ import annotations

import re


def redact_log_excerpt(log_bytes: bytes) -> bytes:
    """Redact common credential header and key/value forms from a UTF-8 log tail."""
    text = log_bytes.decode("utf-8", errors="replace")
    text = re.sub(
        r"(?i)((?:authorization|proxy-authorization)\s*[:=]\s*(?:bearer|basic)\s+)[^\s,;]+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)((?:token|access_token|refresh_token|source_token|api[_-]?key|password|client_secret)\s*[:=]\s*)[^\s,;&]+",
        r"\1[REDACTED]",
        text,
    )
    return text.encode("utf-8")
