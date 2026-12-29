"""The band plans that come with the platform. Each is a file beside this one.

None is in use until an administrator chooses it. docs/sdr/BAND_PLANS.md says where every
line of the plan for the United Kingdom comes from, and a test compares them.
"""

from __future__ import annotations

from importlib import resources  # nosemgrep - Python 3.12 and later only
from typing import Final

from ..contracts import BandPlan, decode


def _load() -> dict[str, BandPlan]:
    folder = resources.files(__package__)
    files = sorted((f for f in folder.iterdir() if f.name.endswith(".json")), key=lambda f: f.name)
    plans = [decode(BandPlan, file.read_bytes(), strict=True) for file in files]
    return {plan.plan_id: plan for plan in plans}


BUILT_IN: Final = _load()
