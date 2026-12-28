"""Biscuit UART->MQTT bridge.

Taps the Biscuit WROOM's text observation stream over the inter-MCU UART and
republishes it to Home Assistant over MQTT (with discovery), keeping the stock
Biscuit firmware intact. See the package README and docs/ for the design.
"""

__version__ = "1.0.0-alpha.10"  # x-release-please-version
