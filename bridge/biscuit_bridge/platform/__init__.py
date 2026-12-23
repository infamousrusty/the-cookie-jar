"""Recon platform contracts v1.

Frozen interface definitions, plus the two small dependency-free mechanisms
built directly on them — the device :class:`~.registry.Registry` and the
in-process :class:`~.bus.EventBus` — shared by the session supervisor,
capability dispatcher, firmware adapters, the live sink and the MQTT/UI
projections. This package imports nothing from the runtime modules it serves
(``runner``, ``mqtt_publisher``, the web UI), so it can be reviewed as design
and reused without side effects.

See ``docs/architecture/unified-recon-integration/08-interface-contracts.md``
for the freeze strategy and the contract register.
"""

from __future__ import annotations

from . import (
    adapter,
    bus,
    capabilities,
    dispatcher,
    envelope,
    errors,
    ids,
    observation,
    registry,
    session,
)
from .adapter import Adapter, DecodeContext, FirmwareInfo
from .bus import DEFAULT_MAXSIZE, EventBus, Subscription
from .capabilities import (
    CAPABILITIES,
    CAPABILITY_IDS,
    CapabilityClass,
    CapabilitySpec,
    capability,
    capability_class,
    is_capability_id,
)
from .dispatcher import Dispatcher, Interlocks, Source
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
from .registry import (
    FINDING_CORRUPT,
    FINDING_NEWER_SCHEMA,
    LABEL_MAX_CHARS,
    REGISTRY_VERSION,
    Device,
    Endpoint,
    Registry,
)
from .session import (
    LINE_BUDGET_PER_S,
    HealthBudget,
    Session,
    SessionHealth,
    SessionStats,
    TokenBucket,
)

__all__ = [
    "CAPABILITIES",
    "CAPABILITY_IDS",
    "CODE_RE",
    "DEFAULT_MAXSIZE",
    "DEVICE_ID_RE",
    "ENVELOPE_VERSION",
    "ERROR_CODES",
    "EVENT_TYPES",
    "FINDING_CORRUPT",
    "FINDING_NEWER_SCHEMA",
    "LABEL_MAX_CHARS",
    "LINE_BUDGET_PER_S",
    "OBSERVATION_VERSION",
    "REGISTRY_VERSION",
    "ULID_RE",
    "Adapter",
    "CapabilityClass",
    "CapabilitySpec",
    "CommandError",
    "DecodeContext",
    "Device",
    "Dispatcher",
    "Endpoint",
    "Envelope",
    "EventBus",
    "EventType",
    "FirmwareInfo",
    "HealthBudget",
    "Interlocks",
    "LiveObservation",
    "Registry",
    "Session",
    "SessionHealth",
    "SessionStats",
    "Source",
    "Subscription",
    "TokenBucket",
    "adapter",
    "bus",
    "capabilities",
    "capability",
    "capability_class",
    "dispatcher",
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
    "registry",
    "session",
    "ulid_timestamp_ms",
]
