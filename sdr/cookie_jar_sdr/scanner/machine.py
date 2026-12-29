"""The states of a scan, and which of them can follow which."""

from __future__ import annotations

from typing import Final

from ..contracts.scanning import ScanState as S

#: What can come next in the course of things.
_NEXT: Final[dict[S, frozenset[S]]] = {
    S.IDLE: frozenset({S.LOADING}),
    # A scan that was paused before a restart is paused after it.
    S.LOADING: frozenset({S.ACQUIRING, S.HOLDING}),
    S.ACQUIRING: frozenset({S.TUNING}),
    S.TUNING: frozenset({S.SETTLING}),
    # Tuned again, if the radio was changed or lost in between.
    S.SETTLING: frozenset({S.MEASURING, S.TUNING}),
    # The next place can lie in what is heard already, and then nothing is tuned.
    S.MEASURING: frozenset({S.DETECTED, S.TUNING}),
    S.DETECTED: frozenset({S.HOLDING, S.RESUMING}),
    # A priority channel is looked at in between, and then the scan comes back.
    S.HOLDING: frozenset({S.RESUMING, S.TUNING}),
    # The next signal may be there already, or the next place.
    S.RESUMING: frozenset({S.TUNING, S.MEASURING, S.DETECTED, S.HOLDING}),
}
#: Out of these the scan can be paused, and can lose the radio.
_AT_WORK: Final = frozenset(
    {S.ACQUIRING, S.TUNING, S.SETTLING, S.MEASURING, S.DETECTED, S.HOLDING, S.RESUMING}
)


def can_follow(before: S, after: S) -> bool:
    """Whether a scan can go from one state to the other."""
    if before.ended:
        return False
    if after.ended or after is before:
        return True
    if before in _AT_WORK and after in (S.ACQUIRING, S.HOLDING):
        return True
    return after in _NEXT[before]


class Impossible(Exception):
    """A scan was about to go into a state that cannot follow. That is a mistake in the
    program, and the scan fails rather than to say something untrue."""


def step(before: S, after: S) -> S:
    """The state after, if it can follow."""
    if not can_follow(before, after):
        raise Impossible(f"{after} after {before}")
    return after
