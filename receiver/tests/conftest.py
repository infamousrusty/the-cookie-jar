"""Put the receiver package on sys.path for the core unit tests.

The ported wardrive-manager core has no Home Assistant dependency, so unlike the
original suite these tests import ``wardrive_receiver`` directly rather than
loading modules under a stub package.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wardrive_receiver.stacks import make_room

# As the service does before it starts a thread (stacks.py).
make_room()
