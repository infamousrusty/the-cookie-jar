#!/usr/bin/env python3
"""Refuse a build of the sniffer that could transmit.

    python check_image.py <build folder> [<nm of the toolchain>]

Three things, read from the built files and not from the source: the program calls only
the functions of the radio's driver that are listed here, the driver's functions for
sending are not in the image, and the program's own function takes the frames (the
driver has an empty one that would be used without a word if a name were wrong).
Standard library only.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ALLOWED = {
    "esp_ieee802154_enable",
    "esp_ieee802154_receive",
    "esp_ieee802154_receive_handle_done",
    "esp_ieee802154_set_channel",
    # Turns the automatic acknowledgements off.
    "esp_ieee802154_set_promiscuous",
    "esp_ieee802154_set_rx_when_idle",
    "esp_ieee802154_sleep",
}
SENDING = re.compile(r"(?:esp_)?ieee802154_transmit(?:_at|_internal)?")


def symbols(nm: str, file: Path) -> list[tuple[str, str]]:
    """Type and name of every symbol in ``file``."""
    listed = subprocess.run([nm, str(file)], capture_output=True, text=True, check=True)
    rows = [line.split() for line in listed.stdout.splitlines()]
    return [(row[-2], row[-1]) for row in rows if len(row) in (2, 3)]


def faults(program: list[tuple[str, str]], image: list[tuple[str, str]]) -> list[str]:
    called = {name for kind, name in program if kind == "U" and "ieee802154" in name}
    found = [f"the program calls {name}" for name in sorted(called - ALLOWED)]
    found += [f"the program does not call {name}" for name in sorted(ALLOWED - called)]
    found += [f"the image has {name}" for _, name in image if SENDING.fullmatch(name)]
    if ("T", "esp_ieee802154_receive_done") not in image:
        found.append("the image does not have the program's esp_ieee802154_receive_done")
    return found


def main(arguments: list[str]) -> int:
    if len(arguments) not in (1, 2):
        print(__doc__, file=sys.stderr)
        return 2
    build, nm = Path(arguments[0]), arguments[1] if len(arguments) == 2 else "nm"
    program = symbols(nm, build / "esp-idf" / "main" / "libmain.a")
    found = faults(program, symbols(nm, build / "sniffer802154.elf"))
    for fault in found:
        print(f"error: {fault}", file=sys.stderr)
    if not found:
        print("ok: this image can only listen")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
