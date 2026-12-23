"""Recon platform contracts v1.

Frozen, pure interface definitions shared by the device registry, session
supervisor, capability dispatcher, firmware adapters, the live sink and the
MQTT/UI projections. This package imports nothing from the runtime modules it
serves, so it can be reviewed as design and reused without side effects.

See ``docs/architecture/unified-recon-integration/08-interface-contracts.md``
for the freeze strategy and the contract register.
"""

from __future__ import annotations

from . import adapter, capabilities, envelope, errors, ids, observation
from .adapter import Adapter, DecodeContext, FirmwareInfo
from .capabilities import (
    CAPABILITIES,
    CAPABILITY_IDS,
    CapabilityClass,
    CapabilitySpec,
    capability,
    capability_class,
    is_capability_id,
)
from .envelope import ENVELOPE_VERSION, EVENT_TYPES, Envelope, EventType
from .errors import CODE_RE, ERROR_CODES, CommandError, is_error_code
from .ids import (
    DEVICE_ID_RE,
    ULID_RE,
    is_device_id,
    is_ulid,
    new_device_id,
    new_ulid,
    ulid_timestamp_ms,
)
from .observation import OBSERVATION_VERSION, LiveObservation

__all__ = [
    "CAPABILITIES",
    "CAPABILITY_IDS",
    "CODE_RE",
    "DEVICE_ID_RE",
    "ENVELOPE_VERSION",
    "ERROR_CODES",
    "EVENT_TYPES",
    "OBSERVATION_VERSION",
    "ULID_RE",
    "Adapter",
    "CapabilityClass",
    "CapabilitySpec",
    "CommandError",
    "DecodeContext",
    "Envelope",
    "EventType",
    "FirmwareInfo",
    "LiveObservation",
    "adapter",
    "capabilities",
    "capability",
    "capability_class",
    "envelope",
    "errors",
    "ids",
    "is_capability_id",
    "is_device_id",
    "is_error_code",
    "is_ulid",
    "new_device_id",
    "new_ulid",
    "observation",
    "ulid_timestamp_ms",
]
