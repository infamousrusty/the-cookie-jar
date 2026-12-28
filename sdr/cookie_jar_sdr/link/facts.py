"""Where ``mqtt`` listens to the controller. The messages are those of
:mod:`..interface.facts`, and all of them go one way."""

from __future__ import annotations

from typing import Final

FACTS_PATH: Final = "/facts"
