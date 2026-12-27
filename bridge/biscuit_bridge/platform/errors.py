"""Stable error-code contract (contract v1).

Error codes are short machine tokens (``[a-z_]{1,48}``), never free text and
never derived from a device's output. They appear in the browser API
(``{"error": code}``), in MQTT command results and in the UI ``ERRORS`` map.

Rule (ADR-P14): a code is **never renamed or reused**. New codes are added to
:data:`ERROR_CODES` additively; ``test_error_codes_stable`` fails if a code
that shipped in a previous release disappears.
"""

from __future__ import annotations

import re

CODE_RE = re.compile(r"[a-z_]{1,48}")


def is_error_code(value: str) -> bool:
    """True if ``value`` matches the frozen error-code grammar."""
    return isinstance(value, str) and CODE_RE.fullmatch(value) is not None


# The closed set of platform error codes. Grouped only for reading; order does
# not matter. Codes carried over from the Biscuit command path keep their exact
# spelling so existing consumers are unaffected.
ERROR_CODES: frozenset[str] = frozenset(
    {
        # Dispatcher / command resolution
        "ok",
        "not_offered",
        "unknown_capability",
        "unknown_command",
        "unknown_key",
        "both_capability_and_key",
        "neither_capability_nor_key",
        "device_not_ready",
        "device_not_found",
        "rate_limited",
        "in_flight",
        "command_timeout",
        "internal",
        # Gating (interlocks) — spellings preserved from commands.py
        "terms_not_accepted",
        "attacks_disabled",
        "attack_requires_confirm",
        "attack_not_accepted_over_mqtt",
        "not_accepted_over_mqtt",
        "audit_unavailable",
        "capability_unavailable_on_transport",
        "not_attested",
        # Argument / value validation — spellings preserved from commands.py
        "args_required",
        "unknown_param",
        "duplicate_param",
        "malformed_args",
        "empty_value",
        "value_too_long",
        "command_too_long",
        "bad_value",
        # Access control — spellings preserved from access.py
        "admin_required",
        "role_unknown",
        "missing_request_header",
        "cross_site_request",
        "receiver_unavailable",
        # Contract validation (envelope / observation / batch)
        "bad_envelope",
        "bad_observation",
        "bad_batch",
        "batch_too_large",
        "newer_schema",
    }
)


class CommandError(Exception):
    """A command could not be accepted. ``code`` is a frozen error code.

    The message is for logs only; callers surface ``code`` to clients.
    """

    __slots__ = ("code",)

    def __init__(self, code: str, detail: str | None = None) -> None:
        if not is_error_code(code):
            raise ValueError(f"not a valid error code: {code!r}")
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code: {code!r}")
        self.code = code
        super().__init__(detail or code)
