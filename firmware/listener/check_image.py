#!/usr/bin/env python3
"""Refuse a build of the listener that could do more than listen and join its network.

    python check_image.py <build folder> [<nm of the toolchain>]

Read from the built files and not from the source: the program calls only the functions of
the radios' drivers that are listed here, and what the drivers and the Bluetooth host have
for sending something of one's own is not in the image. Standard library only.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

RADIO = re.compile(r"(?:esp_(?:wifi|now|ieee802154|ble|bt|bluedroid|phy|rf|coex)|ble|nimble)_\w+")
ALLOWED = {
    # Wi-Fi: to hear networks, and to join one.
    "esp_wifi_clear_ap_list",
    "esp_wifi_connect",
    "esp_wifi_disconnect",
    "esp_wifi_init",
    "esp_wifi_scan_get_ap_record",
    "esp_wifi_scan_start",
    "esp_wifi_set_config",
    "esp_wifi_set_country_code",
    "esp_wifi_set_mode",
    "esp_wifi_set_storage",
    "esp_wifi_start",
    # Bluetooth: to hear what is advertised.
    "ble_gap_disc_active",
    "ble_gap_disc_cancel",
    "ble_gap_ext_disc",
    "ble_hs_cfg",
    "nimble_port_freertos_deinit",
    "nimble_port_freertos_init",
    "nimble_port_init",
    "nimble_port_run",
}
# On the chips with this radio, all of them, and the image has the program's own function
# for a frame (the driver has an empty one that is used without a word otherwise).
ALLOWED_802154 = {
    "esp_coex_wifi_i154_enable",
    "esp_ieee802154_enable",
    "esp_ieee802154_receive",
    "esp_ieee802154_receive_handle_done",
    "esp_ieee802154_set_channel",
    # Turns the automatic acknowledgements off.
    "esp_ieee802154_set_promiscuous",
    "esp_ieee802154_set_rx_when_idle",
    "esp_ieee802154_sleep",
}
SENDING = re.compile(
    r"(?:esp_)?ieee802154_transmit(?:_at|_internal)?"
    r"|esp_now_\w+"
    r"|esp_wifi_(?:80211_tx|action_tx_req|remain_on_channel|set_vendor_ie|beacon_\w+)"
    r"|ble_gap_(?:ext_|periodic_)?(?:adv_(?!rx)\w+|connect\w*)"
    r"|ble_(?:gattc|gatts|l2cap|sm)_\w+"
)


def symbols(nm: str, file: Path) -> list[tuple[str, str]]:
    """Type and name of every symbol in ``file``."""
    listed = subprocess.run([nm, str(file)], capture_output=True, text=True, check=True)
    rows = [line.split() for line in listed.stdout.splitlines()]
    return [(row[-2], row[-1]) for row in rows if len(row) in (2, 3)]


def faults(program: list[tuple[str, str]], image: list[tuple[str, str]]) -> list[str]:
    called = {name for kind, name in program if kind == "U" and RADIO.fullmatch(name)}
    has_802154 = any("ieee802154" in name for name in called)
    allowed = ALLOWED | (ALLOWED_802154 if has_802154 else set())
    needed = {"esp_ieee802154_set_promiscuous"} if has_802154 else set()
    found = [f"the program calls {name}" for name in sorted(called - allowed)]
    found += [f"the program does not call {name}" for name in sorted(needed - called)]
    found += [f"the image has {name}" for _, name in image if SENDING.fullmatch(name)]
    if has_802154 and ("T", "esp_ieee802154_receive_done") not in image:
        found.append("the image does not have the program's esp_ieee802154_receive_done")
    if not called or not image:
        found.append("this is no build of the listener")
    return found


def main(arguments: list[str]) -> int:
    if len(arguments) not in (1, 2):
        print(__doc__, file=sys.stderr)
        return 2
    build, nm = Path(arguments[0]), arguments[1] if len(arguments) == 2 else "nm"
    program = symbols(nm, build / "esp-idf" / "main" / "libmain.a")
    found = faults(program, symbols(nm, build / "listener.elf"))
    for fault in found:
        print(f"error: {fault}", file=sys.stderr)
    if not found:
        print("ok: this image can listen, and join its network")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
