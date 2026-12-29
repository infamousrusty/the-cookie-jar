#!/usr/bin/env python3
"""Take from Ofcom's frequency table what the band plan of the United Kingdom is tested with.

The table is published as data at
https://static.ofcom.org.uk/static/spectrum/data/fatMapping.json, with 2.6 MB. This script
reads a copy of that file and writes a smaller one for the tests: the services up to
6 GHz, and the notes to them. After an update of the table, run it again, and the tests say
which lines of the plan no longer fit. docs/sdr/BAND_PLANS.md has the steps.

Usage::

    python scripts/extract_ofcom_table.py fatMapping.json
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
TARGET = REPO / "sdr" / "tests" / "data" / "ofcom_table.json"
PAGE = REPO / "docs" / "sdr" / "BAND_PLANS.md"
HIGHEST_HZ = 6_000_000_000

#: A note of the United Kingdom, or one of the Radio Regulations.
NOTE = re.compile(r"\b(?:UK\d+(?:\.\d+)*[A-Za-z]?|5\.\d{2,3}[A-Z]{0,2})\b")


def extract(table: dict[str, Any], page: str) -> dict[str, Any]:
    """Every band with its services, and the notes that the page names."""
    services: dict[tuple[int, int], dict[str, list[str]]] = {}
    for row in table["bands"]:
        if row["lf"] < HIGHEST_HZ:
            band = services.setdefault((row["lf"], row["uf"]), {"p": [], "s": []})
            band[row["cat"]].append(row["s"])
    notes = {note["cid"]: note["t"] for note in table["footnotes"]}
    return {
        "source": "https://static.ofcom.org.uk/static/spectrum/data/fatMapping.json",
        "updated": table["date_updated"],
        "copyright": "Ofcom",
        "terms_of_use": table["terms_of_use"],
        "bands": [
            {"low_hz": low, "high_hz": high, "primary": sorted(b["p"]), "secondary": sorted(b["s"])}
            for (low, high), b in sorted(services.items())
        ],
        "notes": {name: notes[name] for name in sorted(set(NOTE.findall(page))) if name in notes},
    }


def written(extract: dict[str, Any]) -> str:
    """As JSON, with one line for each band and note, so that a change can be read."""
    parts = []
    for name, value in extract.items():
        if name == "bands":
            lines = ",\n".join(f"    {json.dumps(band)}" for band in value)
            parts.append(f'  "bands": [\n{lines}\n  ]')
        else:
            text = json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\n  ")
            parts.append(f'  "{name}": {text}')
    return "{\n" + ",\n".join(parts) + "\n}\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("table", type=Path, help="a copy of fatMapping.json")
    table = json.loads(parser.parse_args().table.read_text(encoding="utf-8"))
    made = extract(table, PAGE.read_text(encoding="utf-8"))
    TARGET.parent.mkdir(exist_ok=True)
    TARGET.write_text(written(made), encoding="utf-8")
    print(f"{len(made['bands'])} bands and {len(made['notes'])} notes, updated {made['updated']}")


if __name__ == "__main__":
    main()
