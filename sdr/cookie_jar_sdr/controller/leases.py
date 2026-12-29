"""Who may use which radio. Rules and a clock, and nothing else.

A lease is held in memory only. It lasts for half a minute, so after a restart of the
controller there is nothing worth reading back: whoever still wants the radio asks
again, and the new term makes every older command void.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable
from typing import Final, NamedTuple

import msgspec

from ..contracts import (
    PRIORITY,
    ContractError,
    IdKind,
    LeasePurpose,
    ReceiverLease,
    new_id,
    now,
)
from ..link.nodes import LEASE_S

#: Whoever holds a lease renews it about this often.
RENEW_S: Final = 10.0


class _Held(NamedTuple):
    lease: ReceiverLease
    #: On the clock that does not jump.
    ends: float


class Leases:
    """One lease at most for each radio."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._fence = 0
        self._held: dict[str, _Held] = {}

    def of(self, device_id: str) -> ReceiverLease | None:
        """The lease of a radio, if it is still good."""
        held = self._held.get(device_id)
        return None if held is None or held.ends <= self._clock() else held.lease

    def held_by(self, device_id: str, holder_id: str, lease_id: str | None = None) -> ReceiverLease:
        """The lease of this holder, or a refusal. With a number it must be that one."""
        lease = self.of(device_id)
        if lease is None or lease.holder_id != holder_id or lease_id not in (None, lease.lease_id):
            raise ContractError("no_lease")
        return lease

    def changes_hands(
        self, device_id: str, purpose: LeasePurpose, holder_id: str, *, take_over: bool = False
    ) -> bool:
        """Whether there would be a new lease, or a refusal.

        A higher purpose takes it from a lower one. Between equals the one who has it
        keeps it, unless ``take_over`` says otherwise. That is also how a person moves a
        radio from one of their pages to another.
        """
        present = self.of(device_id)
        if present is None:
            return True
        if present.holder_id == holder_id and present.purpose is purpose:
            return take_over
        if PRIORITY[purpose] <= PRIORITY[present.purpose] and not take_over:
            raise ContractError("in_use", present.holder_name)
        return True

    def take(
        self,
        device_id: str,
        purpose: LeasePurpose,
        holder_id: str,
        holder_name: str,
        *,
        term: int,
        take_over: bool = False,
    ) -> tuple[ReceiverLease, bool]:
        """Get a radio or keep it. Says whether that made a new lease."""
        present = self.of(device_id)
        at = now()
        ends = at + dt.timedelta(seconds=LEASE_S)
        changed = self.changes_hands(device_id, purpose, holder_id, take_over=take_over)
        if present is not None and not changed:
            # The clock on the wall may have been set back in the meantime.
            ends = max(ends, present.acquired_at + dt.timedelta(seconds=1))
            lease = msgspec.structs.replace(present, expires_at=ends)
        else:
            self._fence += 1
            lease = ReceiverLease(
                lease_id=new_id(IdKind.LEASE),
                device_id=device_id,
                purpose=purpose,
                holder_id=holder_id,
                holder_name=holder_name,
                term=term,
                fence=self._fence,
                acquired_at=at,
                expires_at=ends,
            )
        self._held[device_id] = _Held(lease, self._clock() + LEASE_S)
        return lease, changed

    def end(self, device_id: str) -> ReceiverLease | None:
        """End a lease now. The one that was, run out or not."""
        held = self._held.pop(device_id, None)
        return None if held is None else held.lease

    def run_out(self) -> list[str]:
        """The radios whose lease nobody has renewed. They stay in here until ``end``."""
        moment = self._clock()
        return [device_id for device_id, held in self._held.items() if held.ends <= moment]

    def raise_term(self, device_ids: Iterable[str], term: int) -> None:
        """Go on with these radios under a higher term, with the same holders."""
        for device_id in device_ids:
            held = self._held.get(device_id)
            if held is not None:
                self._fence += 1
                fresh = msgspec.structs.replace(held.lease, term=term, fence=self._fence)
                self._held[device_id] = held._replace(lease=fresh)
