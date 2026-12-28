"""How long to leave a Biscuit alone before connecting to it again.

The same for the app's own link (``link.py``) and the integration's, which vendors
this file: either can lose the Biscuit that the other has as well.
"""

from __future__ import annotations

# Seconds before an attempt after a loss or a failure: doubled each time, up to
# the longest.
FIRST_PAUSE = 1.0
LONGEST_PAUSE = 60.0
_DOUBLINGS = 6  # 1, 2, 4 … 60
# Each pause is shortened by up to this part of it, so that two programs that lost
# the same Biscuit do not go on asking for it at the same moments.
JITTER = 0.25
# A link that held this long was sound: the next loss starts with a short pause
# again. One that ends sooner goes on with the longer ones.
SOUND_AFTER = 60.0


def pause_before(attempts: int, chance: float) -> float:
    """Seconds to wait after this many attempts; ``chance`` is a random number below 1."""
    pause = min(FIRST_PAUSE * 2.0 ** min(attempts, _DOUBLINGS), LONGEST_PAUSE)
    return pause * (1.0 - JITTER * chance)
