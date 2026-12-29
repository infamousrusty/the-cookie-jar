"""``python -m cookie_jar_sdr.api``."""

from __future__ import annotations

import sys

from ..runtime import run
from .service import other_sockets, serve

if __name__ == "__main__":
    sys.exit(run("api", serve, others=other_sockets))
