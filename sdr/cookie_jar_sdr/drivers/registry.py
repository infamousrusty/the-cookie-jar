"""Which drivers there are, and which of them an agent uses."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib import import_module
from typing import Final

from .base import Driver, RadioError

#: The module of each driver. It is loaded when it is used, because each needs a
#: library that other images do not have.
DRIVERS: Final[dict[str, str]] = {
    "rtlsdr": "rtlsdr",
    "soapy": "soapy",
    "rtltcp": "rtltcp",
    "espsdr": "espsdr",
    "simulated": "simulated",
}

#: What a person reads.
TITLES: Final[dict[str, str]] = {
    "rtlsdr": "RTL-SDR stick by USB",
    "soapy": "SoapySDR, also through a SoapyRemote server",
    "rtltcp": "RTL-SDR stick behind an rtl_tcp server",
    "espsdr": "ESP32 board with ESP-SDR, by USB or serial line",
    "simulated": "Simulated radio",
}


def chosen(names: str) -> tuple[str, ...]:
    """The names in a list such as ``rtlsdr,soapy``, or ``ValueError``."""
    found = tuple(dict.fromkeys(name.strip() for name in names.split(",") if name.strip()))
    if not found or not DRIVERS.keys() >= set(found):
        raise ValueError(f"choose from {', '.join(DRIVERS)}")
    return found


def load(name: str, environment: Mapping[str, str]) -> Driver:
    """This driver, with what the environment says about it.

    Raises ``ValueError`` for a wrong setting, and :class:`~.base.RadioError` if the
    driver cannot work on this machine.
    """
    try:
        module = import_module(f".{DRIVERS[name]}", __package__)  # nosemgrep - a fixed list
    except ModuleNotFoundError as exc:
        raise RadioError("driver_missing", str(exc)) from None
    create: Callable[[Mapping[str, str]], Driver] = module.create
    return create(environment)
