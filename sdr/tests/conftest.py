"""Put the package and the shared test data on ``sys.path``."""

from __future__ import annotations

import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
for folder in (TESTS.parent, TESTS, TESTS.parents[1] / "scripts"):
    sys.path.insert(0, str(folder))
# The platform starts programs of its own, some of them in another folder.
os.environ["PYTHONPATH"] = str(TESTS.parent)


def pytest_configure(config):
    """A warning of today is an error of the next Python."""
    config.addinivalue_line("filterwarnings", "error")
    # Also where pytest-xdist is not installed.
    config.addinivalue_line("markers", "xdist_group(name): run one after the other")
