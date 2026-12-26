"""For tests of what is behind ``sighting``: put an observation into a table under a made-up id."""

from dataclasses import replace

from biscuit_bridge.heard import HeardTable
from biscuit_bridge.identity import MacMode
from biscuit_bridge.sighting import Observation, Policy, sighting


def hear(table: HeardTable, obs: Observation, shown: str = "", *, looked_for: str = "") -> None:
    """``table`` hears ``obs``, shown as ``shown``, or by its address when that is empty."""
    everything = Policy(MacMode.RAW, b"", min_rssi=-120, ref_key=table.ref_key)
    seen = sighting(obs, everything)
    assert seen is not None
    table.note(replace(seen, id=shown or seen.id), looked_for=looked_for)
