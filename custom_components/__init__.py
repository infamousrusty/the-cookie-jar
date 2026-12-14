"""Package marker so the test harness imports integrations from this directory.

Home Assistant's test core ships its own ``custom_components`` package; without
this file the directory is only a namespace package and loses to it (see
tests/ha_integration/conftest.py). It is not part of the installed integration.
"""
