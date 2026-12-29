"""``python -m cookie_jar_sdr.gate``."""

from __future__ import annotations

import socket
import sys

from ..runtime import run
from .service import serve

if __name__ == "__main__":
    # It opens its port and gives this up as well, before anybody can call.
    sys.exit(run("gate", serve, others=lambda _: (socket.AF_INET,)))
