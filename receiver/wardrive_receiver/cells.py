"""The cells of mobile networks, as WiGLE's export writes them.

It has no columns for them. The type of the row is the technology, and the column for the
address holds the network, the area and the cell: ``<MCC and MNC>_<LAC or TAC>_<cell>``.
A CDMA cell has a key of three other numbers, which stay together in that column.
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

_KEY = re.compile(r"([0-9]{3})([0-9]{2,3})_([0-9]{1,19})_([0-9]{1,19})")


class _Technology(NamedTuple):
    generation: str
    area: str = ""  # the column for the area; none where the key is another one
    # The largest numbers that the network can send (3GPP TS 23.003). A phone that does
    # not know one says so with a number above them. A cell of GSM has 16 bits only, but
    # Android gives a 3G cell through the same call, and apps wrote both down as GSM.
    last_area: int = 0xFFFF
    last_cell: int = 0xFFF_FFFF


_GSM = _Technology("2G", "lac")
_WCDMA = _Technology("3G", "lac")
_LTE = _Technology("4G", "tac")
_NR = _Technology("5G", "tac", 0xFF_FFFF, 0xF_FFFF_FFFF)

TECHNOLOGIES = {
    "GSM": _GSM,
    "CDMA": _Technology("2G"),
    "WCDMA": _WCDMA,
    "UMTS": _WCDMA,
    "LTE": _LTE,
    "NR": _NR,
    "5G": _NR,
}


def read_cell(technology: str, key: Any) -> dict[str, str]:
    """What the names of a row's technology and of its cell say, by the index's columns."""
    known = TECHNOLOGIES.get(technology)
    if known is None:
        return {}
    said = {"network_generation": known.generation}
    match = _KEY.fullmatch(str(key or "").strip())
    if match is None or not known.area:
        return said
    said["mcc"], said["mnc"] = match[1], match[2]
    area, cell = int(match[3]), int(match[4])
    if area <= known.last_area:
        said[known.area] = str(area)
    if cell <= known.last_cell:
        said["cell_id"] = str(cell)
        if known is _NR:
            said["nci"] = str(cell)
    return said
