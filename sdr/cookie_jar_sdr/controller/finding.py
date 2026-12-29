"""Which found radio is which known one."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from ..contracts import FoundRadio
from ..store.devices import DeviceRow


def match(
    found: Iterable[FoundRadio], known: Iterable[DeviceRow]
) -> tuple[dict[str, FoundRadio], list[FoundRadio]]:
    """The known radios that are there, by id, and those that are new.

    A radio in the place where it was is the same one. One that was moved is known
    again by its serial number, but only if that leaves no doubt: many sticks are sold
    with the same number, and then a wrong guess would swap two antennas.
    """
    free = {row.device_id: row for row in known}
    by_locator = {row.found.locator: row.device_id for row in free.values()}
    here: dict[str, FoundRadio] = {}
    rest: list[FoundRadio] = []
    for radio in found:
        device_id = by_locator.pop(radio.locator, None)
        if device_id is None:
            rest.append(radio)
        else:
            here[device_id] = radio
            del free[device_id]

    absent = defaultdict(list)
    for row in free.values():
        absent[row.found.identity].append(row.device_id)
    appeared = defaultdict(list)
    for radio in rest:
        appeared[radio.identity].append(radio)
    new: list[FoundRadio] = []
    for identity, radios in appeared.items():
        candidates = absent.get(identity, [])
        if identity[2] and len(radios) == len(candidates) == 1:
            here[candidates[0]] = radios[0]
        else:
            new.extend(radios)
    return here, new
