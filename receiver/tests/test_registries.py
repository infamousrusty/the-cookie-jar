"""The lists of makers in the package are whole, in order, and name where they are from."""

from __future__ import annotations

import csv
import re
from pathlib import Path

import pytest

DATA = Path(__file__).parents[1] / "wardrive_receiver/data"


def _rows(name):
    with (DATA / name).open(encoding="utf-8", newline="") as file:
        return [tuple(row.values()) for row in csv.DictReader(file)]


@pytest.mark.parametrize(
    ("name", "key", "at_least"),
    [
        ("ieee_oui.csv", r"[0-9A-F]{6}|[0-9A-F]{7}|[0-9A-F]{9}", 50_000),
        ("bluetooth_company_ids.csv", None, 3_000),
        ("bluetooth_service_uuids.csv", None, 500),
    ],
)
def test_a_list_is_whole_and_names_nothing_twice(name, key, at_least):
    rows = _rows(name)
    keys = [row[0] for row in rows]
    assert len(rows) >= at_least
    assert len(set(keys)) == len(keys)
    assert all(row[1].strip() == row[1] and row[1] and row[1].isprintable() for row in rows)
    if key:
        assert all(re.fullmatch(key, one) for one in keys)


def test_the_longest_prefix_wins(database_registry):
    """A block of 24 bits can be shared out among makers with 28 or 36 bits each."""
    prefixes = dict(_rows("ieee_oui.csv"))
    small = next(p for p in prefixes if len(p) == 9 and prefixes[p] != prefixes.get(p[:6]))
    address = ":".join((small + "001")[at : at + 2] for at in range(0, 12, 2))
    assert database_registry.lookup_vendor(address)["vendor_name"] == prefixes[small]


def test_where_the_lists_are_from_is_said_beside_them():
    script = (Path(__file__).parents[2] / "scripts/update_registries.py").read_text("utf-8")
    said = (DATA / "README.md").read_text(encoding="utf-8")
    for digest in re.findall(r"[0-9a-f]{64}", script):
        assert digest in said


@pytest.fixture
def database_registry(tmp_path):
    from wardrive_receiver.database import WardriveDatabase

    database = WardriveDatabase(tmp_path / "index.sqlite3")
    database.initialize_sync()
    return database.registry
