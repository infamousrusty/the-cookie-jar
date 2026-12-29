"""``python -m cookie_jar_sdr.uplink``."""

from __future__ import annotations

import socket
import sys

from ..runtime import run
from .service import serve

if __name__ == "__main__":
    sys.exit(run("uplink", serve, others=lambda _: (socket.AF_INET, socket.AF_INET6)))
