"""``python -m cookie_jar_sdr.dsp``."""

from __future__ import annotations

import sys

from ..runtime import run
from .service import serve

if __name__ == "__main__":
    sys.exit(run("dsp", serve))
