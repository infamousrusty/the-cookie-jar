"""Capability dispatcher and per-transport routing (ADR-0021 / 0025 / 0026).

The dispatcher is the one place a capability request is resolved and gated
before it reaches a device session. It maps a request ``(device_id,
capability, args)`` to the live :class:`~biscuit_bridge.platform.session.Session`
for that device, after four checks, in order:

1. the device exists in the registry and is enabled (``device_not_found``);
2. the capability is a known, frozen id (``unknown_capability``);
3. a session is bound for the device (``device_not_ready``) and the device
   actually offers the capability (``not_offered``);
4. the device's transport can carry it (``capability_unavailable_on_transport``,
   ADR-0025 — a Biscuit reached over the BLE proxy cannot do BT Classic);
5. the risk-class gating passes.

Gating (ADR-0021, owner decision D1): ``passive`` and ``active`` capabilities
pass; an ``intrusive`` capability is refused over MQTT on every profile
(``attack_not_accepted_over_mqtt``) and, from the interface, is held behind the
three interlocks and the own-equipment attestation — terms accepted, attacks
enabled, attested, and a per-invocation confirmation. The interlock state is
supplied by the host (this module reads it, never stores it), so the dispatcher
stays pure and testable.

Nothing imports the dispatcher at runtime yet; the existing Biscuit command
path in ``runner.py`` is unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from .capabilities import CapabilityClass, capability_class, is_capability_id
from .errors import CommandError
from .registry import Registry
from .session import Session


class Source(StrEnum):
    """Where a command came from. Over MQTT the sender cannot be authenticated."""

    INTERFACE = "interface"
    MQTT = "mqtt"


@dataclass(frozen=True, slots=True)
class Interlocks:
    """Host-supplied interlock state for an intrusive request (ADR-0021/P15).

    All default to closed, so an unconfigured call can never arm an attack.
    """

    terms_accepted: bool = False
    attacks_enabled: bool = False
    attested: bool = False


# A fully-closed interlock set, the safe default for a request that supplies
# none: an intrusive capability can never be armed by an unconfigured call.
CLOSED_INTERLOCKS = Interlocks()

# Capabilities a transport cannot carry (ADR-0025). A Biscuit reached over the
# Home Assistant BLE proxy is BLE-only, so BT Classic (BR/EDR) cannot ride it.
TRANSPORT_REFUSED: dict[str, frozenset[str]] = {
    "proxy": frozenset({"bt.classic.scan"}),
}


@dataclass(frozen=True, slots=True)
class _Binding:
    session: Session
    offered: frozenset[str]


class Dispatcher:
    """Resolve, gate and route capability requests to device sessions."""

    __slots__ = ("_bindings", "_registry", "_sent")

    def __init__(self, registry: Registry) -> None:
        self._registry = registry
        self._bindings: dict[str, _Binding] = {}
        self._sent: dict[str, int] = {}

    def bind(self, device_id: str, session: Session, offered: frozenset[str]) -> None:
        """Attach a live session and the capability set the device offers."""
        self._bindings[device_id] = _Binding(session, frozenset(offered))

    def unbind(self, device_id: str) -> None:
        self._bindings.pop(device_id, None)

    def session(self, device_id: str) -> Session | None:
        """The live session of a device; ``None`` when there is none."""
        binding = self._bindings.get(device_id)
        return None if binding is None else binding.session

    def sent(self, device_id: str) -> int:
        """How many commands went to a device, a stop included.

        Whoever started a scan sees by it that somebody else has used the device since.
        """
        return self._sent.get(device_id, 0)

    @property
    def bound(self) -> tuple[str, ...]:
        return tuple(self._bindings)

    def _gate(self, capability: str, source: Source, confirm: bool, interlocks: Interlocks) -> None:
        if capability_class(capability) is not CapabilityClass.INTRUSIVE:
            return  # passive / active are not held behind the interlocks
        if source is Source.MQTT:
            # The MQTT sender is unknown on every profile (owner decision D1).
            raise CommandError("attack_not_accepted_over_mqtt")
        if not interlocks.terms_accepted:
            raise CommandError("terms_not_accepted")
        if not interlocks.attacks_enabled:
            raise CommandError("attacks_disabled")
        if not interlocks.attested:
            raise CommandError("not_attested")
        if not confirm:
            raise CommandError("attack_requires_confirm")

    async def dispatch(
        self,
        device_id: str,
        capability: str,
        args: Mapping[str, str],
        *,
        source: Source = Source.INTERFACE,
        confirm: bool = False,
        interlocks: Interlocks = CLOSED_INTERLOCKS,
    ) -> None:
        device = self._registry.get(device_id)
        if device is None or not device.enabled:
            raise CommandError("device_not_found")
        if not is_capability_id(capability):
            raise CommandError("unknown_capability")
        binding = self._bindings.get(device_id)
        if binding is None:
            raise CommandError("device_not_ready")
        if capability not in binding.offered:
            raise CommandError("not_offered")
        if capability in TRANSPORT_REFUSED.get(device.endpoint.transport, frozenset()):
            raise CommandError("capability_unavailable_on_transport")
        self._gate(capability, source, confirm, interlocks)
        # Before it is written: one that did not arrive for certain counts as well.
        self._sent[device_id] = self.sent(device_id) + 1
        await binding.session.send(capability, dict(args))

    async def stop(self, device_id: str) -> None:
        """End whatever the device is doing. Asks for nothing: a stop is always allowed."""
        binding = self._bindings.get(device_id)
        if binding is None:
            raise CommandError("device_not_ready")
        self._sent[device_id] = self.sent(device_id) + 1
        await binding.session.stop()
