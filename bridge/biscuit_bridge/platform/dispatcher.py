"""Capability dispatcher and per-transport routing (ADR-0021 / 0025 / 0026 / 0070).

The dispatcher is the one place a capability request is resolved and gated
before it reaches a device session. It maps a request ``(device_id,
capability, args)`` to the live :class:`~biscuit_bridge.platform.session.Session`
for that device, after these checks, in order:

1. the device exists in the registry and is enabled (``device_not_found``);
2. the capability is a known, frozen id (``unknown_capability``);
3. a session is bound for the device (``device_not_ready``) and the device
   actually offers the capability (``not_offered``);
4. the device's transport can carry it (``capability_unavailable_on_transport``,
   ADR-0025 — a Biscuit reached over the BLE proxy cannot do BT Classic);
5. the risk-class gating passes;
6. the device has not been given too much lately (``rate_limited``).

Gating (ADR-0021, ADR-0036, owner decision D1): over MQTT, whose sender nobody
knows, only a ``passive`` capability passes (``not_accepted_over_mqtt``,
``attack_not_accepted_over_mqtt``). From the interface an ``active`` one passes too,
and an ``intrusive`` one is held behind the three interlocks and the own-equipment
attestation — terms accepted, attacks enabled, attested, and a per-invocation
confirmation. The interlock state is supplied by the host (this module reads it,
never stores it), so the dispatcher stays testable.

On record (``docs/audit-log.md``) is what is not ``passive``: refused, or before it is
sent and after. The host supplies the log as well. Without one, or for an ``intrusive``
one that cannot be written down in time, nothing is sent (``audit_unavailable``).

The Biscuit does not come this way: its commands go through ``runner.py``.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .. import audit
from ..catalogue import ACTIVE, ATTACK
from .capabilities import CapabilityClass, capability_class, is_capability_id
from .errors import CommandError
from .registry import Device, Registry
from .session import Session


class Source(StrEnum):
    """Where a command came from. Over MQTT the sender cannot be authenticated."""

    INTERFACE = audit.INTERFACE
    MQTT = audit.MQTT


#: Takes a record of the audit log and says when it is on disk; never waits itself.
PutOnRecord = Callable[[dict[str, Any]], Future[bool]]

# How the audit log calls the classes that it has.
_ON_RECORD = {CapabilityClass.ACTIVE: ACTIVE, CapabilityClass.INTRUSIVE: ATTACK}

# So many commands a device takes at once, and then one each so many seconds. Enough for
# somebody who changes their mind, and too little to keep a board from its work. A stop
# is not counted.
AT_ONCE = 4
EACH_SECONDS = 1.0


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

    __slots__ = ("_bindings", "_clock", "_free_at", "_put_on_record", "_registry", "_sent")

    def __init__(
        self,
        registry: Registry,
        put_on_record: PutOnRecord | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._registry = registry
        self._put_on_record = put_on_record
        self._clock = clock
        # When a device will have worked off, at the pace above, what it was given.
        self._free_at: dict[str, float] = {}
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
        kind = capability_class(capability)
        if kind is CapabilityClass.PASSIVE:
            return
        if source is Source.MQTT:
            # The MQTT sender is unknown on every profile (owner decision D1).
            attack = kind is CapabilityClass.INTRUSIVE
            raise CommandError(
                "attack_not_accepted_over_mqtt" if attack else "not_accepted_over_mqtt"
            )
        if kind is CapabilityClass.ACTIVE:
            return  # not held behind the interlocks
        if not interlocks.terms_accepted:
            raise CommandError("terms_not_accepted")
        if not interlocks.attacks_enabled:
            raise CommandError("attacks_disabled")
        if not interlocks.attested:
            raise CommandError("not_attested")
        if not confirm:
            raise CommandError("attack_requires_confirm")

    def _pace(self, device_id: str) -> None:
        now = self._clock()
        free_at = max(self._free_at.get(device_id, now), now) + EACH_SECONDS
        if free_at - now > AT_ONCE * EACH_SECONDS:
            raise CommandError("rate_limited")
        self._free_at[device_id] = free_at

    def _binding(
        self, device: Device, capability: str, source: Source, confirm: bool, interlocks: Interlocks
    ) -> _Binding:
        """The session that may be given ``capability`` now; raises the first objection."""
        binding = self._bindings.get(device.device_id)
        if binding is None:
            raise CommandError("device_not_ready")
        if capability not in binding.offered:
            raise CommandError("not_offered")
        if capability in TRANSPORT_REFUSED.get(device.endpoint.transport, frozenset()):
            raise CommandError("capability_unavailable_on_transport")
        self._gate(capability, source, confirm, interlocks)
        self._pace(device.device_id)
        return binding

    async def dispatch(
        self,
        device_id: str,
        capability: str,
        args: Mapping[str, str],
        *,
        source: Source = Source.INTERFACE,
        user: str | None = None,
        confirm: bool = False,
        interlocks: Interlocks = CLOSED_INTERLOCKS,
    ) -> None:
        """Send one command, or raise :class:`CommandError`.

        ``user`` is the id Home Assistant gives whoever asked. The values in ``args`` get
        on record, so none may be a secret: an adapter takes the name of one instead.
        """
        device = self._registry.get(device_id)
        if device is None or not device.enabled:
            raise CommandError("device_not_found")
        if not is_capability_id(capability):
            raise CommandError("unknown_capability")
        entry = self._entry(device, capability, args, audit.Caller(source.value, user))
        try:
            binding = self._binding(device, capability, source, confirm, interlocks)
        except CommandError as err:
            if entry is not None and self._put_on_record is not None:
                self._put_on_record(audit.outcome(entry, audit.REFUSED, err.code))
            raise
        if entry is None:
            await self._send(binding, device_id, capability, args)
        else:
            await self._send_on_record(entry, binding, device_id, capability, args)

    @staticmethod
    def _entry(
        device: Device, capability: str, args: Mapping[str, str], caller: audit.Caller
    ) -> dict[str, Any] | None:
        """The record of an attempt; ``None`` for a capability that is not on record."""
        kind = _ON_RECORD.get(capability_class(capability))
        if kind is None:
            return None
        asked = " ".join((capability, *(f"{name}={value}" for name, value in args.items())))
        return audit.record(
            audit.ATTEMPT,
            capability,
            kind.value,
            caller,
            device=device.endpoint.locator,
            frame=asked,
        )

    async def _send_on_record(
        self,
        entry: dict[str, Any],
        binding: _Binding,
        device_id: str,
        capability: str,
        args: Mapping[str, str],
    ) -> None:
        put = self._put_on_record
        if put is None:
            raise CommandError(audit.AUDIT_UNAVAILABLE)
        written, before = put(entry), self.sent(device_id)
        try:
            if entry["class"] == ATTACK.value:
                if not await audit.on_record(written):
                    raise CommandError(audit.AUDIT_UNAVAILABLE)
                if self.sent(device_id) != before:
                    # Somebody stopped the device, or gave it something else, in between.
                    raise CommandError("in_flight")
            await self._send(binding, device_id, capability, args)
        except (Exception, asyncio.CancelledError) as exc:
            code = exc.code if isinstance(exc, CommandError) else "internal"
            put(audit.outcome(entry, audit.FAILED, code))
            raise
        put(audit.outcome(entry, audit.SENT))

    async def _send(
        self, binding: _Binding, device_id: str, capability: str, args: Mapping[str, str]
    ) -> None:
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
