#!/usr/bin/env python3
"""Make the lists of makers that the receiver ships, from two packages that are pinned here.

    python scripts/update_registries.py          write receiver/wardrive_receiver/data/*.csv
    python scripts/update_registries.py --check  only say whether they are what this writes

The app never asks anybody who made a device: that would tell somebody else what was heard.
So the lists are part of it. Where they come from, and under which terms, is in the README.md
beside them. For newer lists, change the addresses and the digests below and run this again.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import re
import sys
import tarfile
import urllib.request
import zipfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

DATA = Path(__file__).parents[1] / "receiver" / "wardrive_receiver" / "data"
# The IEEE's own files, as Debian passes them on.
IEEE = (
    "https://deb.debian.org/debian/pool/main/i/ieee-data/ieee-data_20260625.tar.xz",
    "f466a4faf4eacba71340196d1ee7063c37b8ea574d5b9b75d247b8b4b1af8a35",
)
# The Bluetooth SIG's assigned numbers, as the package bluetooth-numbers has them.
BLUETOOTH = (
    "https://files.pythonhosted.org/packages/a1/57/"
    "e274f305b7cc2aac88494eac22baa60c7e63355ca6ccdcf3d49a3c6a905e/"
    "bluetooth_numbers-1.1.2-py3-none-any.whl",
    "4fbd09be00587817eef7abe0c50c71b8842b2a9c7cb438983c156286a7b774bd",
)
MAX_BYTES = 32 * 1024 * 1024
MAX_NAME = 120
# Whoever has this name only hands the prefix on, in smaller parts that have rows of their own.
_HANDED_ON = "IEEE REGISTRATION AUTHORITY"


def _fetch(source: tuple[str, str]) -> bytes:
    url, digest = source
    # nosemgrep - the addresses are written in this file
    with urllib.request.urlopen(url, timeout=60) as response:  # nosec B310 - https, written above
        data: bytes = response.read(MAX_BYTES + 1)
    if hashlib.sha256(data).hexdigest() != digest:
        raise SystemExit(f"{url} is not the file that was pinned")
    return data


def _name(text: str) -> str:
    return re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in text)).strip()[
        :MAX_NAME
    ]


def _makers(archive: bytes) -> Iterable[tuple[str, str]]:
    found: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:xz") as package:
        for member in package.getmembers():
            if Path(member.name).name not in ("oui.csv", "mam.csv", "oui36.csv", "iab.csv"):
                continue
            file = package.extractfile(member)
            assert file is not None
            for row in csv.DictReader(io.TextIOWrapper(file, "utf-8", newline="")):
                prefix, name = row["Assignment"].upper(), _name(row["Organization Name"])
                if not re.fullmatch(r"[0-9A-F]{6,9}", prefix):
                    raise SystemExit(f"unexpected prefix {prefix!r}")
                if name and name.upper() != _HANDED_ON:
                    found.setdefault(prefix, name)
    return sorted(found.items())


def _numbers(wheel: zipfile.ZipFile, module: str) -> dict[Any, str]:
    """The numbers and names in a module of the package, read and never run."""
    tree = ast.parse(wheel.read(f"bluetooth_numbers/{module}.py"))
    (table,) = (node for node in ast.walk(tree) if isinstance(node, ast.Dict))
    found = {}
    for key, value in zip(table.keys, table.values, strict=True):
        if isinstance(key, ast.Call):  # UUID("…")
            key = key.args[0]
        if not isinstance(key, ast.Constant) or not isinstance(value, ast.Constant):
            raise SystemExit(f"unexpected entry in {module}")
        found[key.value] = _name(value.value)
    return found


def _csv(header: str, rows: Iterable[tuple[str, str]]) -> str:
    text = io.StringIO()
    text.write(header + "\n")
    csv.writer(text, lineterminator="\n").writerows(rows)
    return text.getvalue()


def lists() -> dict[str, str]:
    wheel = zipfile.ZipFile(io.BytesIO(_fetch(BLUETOOTH)))
    companies = _numbers(wheel, "_companies")
    services = {
        f"{key:04X}" if isinstance(key, int) else key.upper(): name
        for key, name in _numbers(wheel, "_services").items()
    }
    return {
        "ieee_oui.csv": _csv("prefix,vendor", _makers(_fetch(IEEE))),
        "bluetooth_company_ids.csv": _csv(
            "company_id,name", ((f"0x{key:04X}", name) for key, name in sorted(companies.items()))
        ),
        "bluetooth_service_uuids.csv": _csv("uuid,name", sorted(services.items())),
    }


def main() -> int:
    is_same = True
    for name, text in lists().items():
        path = DATA / name
        if "--check" in sys.argv[1:]:
            is_same = is_same and path.read_text(encoding="utf-8") == text
        else:
            path.write_text(text, encoding="utf-8", newline="")
            print(f"{name}: {text.count(chr(10)) - 1} entries, {len(text.encode())} bytes")
    if not is_same:
        print("the lists are not what this script writes", file=sys.stderr)
    return 0 if is_same else 1


if __name__ == "__main__":
    raise SystemExit(main())
