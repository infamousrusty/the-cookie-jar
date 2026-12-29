"""Offline IEEE and Bluetooth assigned-number lookups with provenance."""

from __future__ import annotations

import csv
import json
import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import json_text

_LOGGER = logging.getLogger(__name__)
MAX_REGISTRY_FILE_BYTES = 20 * 1024 * 1024
MAX_REGISTRY_ROWS = 500_000
# Of the services in one record, which are a few dozen at most in an advertisement.
MAX_SERVICES = 64
_MAX_SERVICE_UUID = 64
_SERVICES_READ = MAX_SERVICES * _MAX_SERVICE_UUID  # characters

# What the IEEE calls the blocks of addresses that it gives out, by the bits it decides.
_BLOCKS = {24: "IEEE MA-L", 28: "IEEE MA-M", 36: "IEEE MA-S"}


def normalise_address(value: Any) -> tuple[str, bool, bool]:
    """Return contiguous uppercase hex, locally-administered flag and multicast flag."""
    raw = re.sub(r"[^0-9A-Fa-f]", "", str(value or "")).upper()
    if len(raw) != 12 or not re.fullmatch(r"[0-9A-F]{12}", raw):
        return "", False, False
    first = int(raw[:2], 16)
    return raw, bool(first & 0x02), bool(first & 0x01)


# The end of the Bluetooth base UUID, on which every service that has a number stands.
_ON_THE_BASE = "00001000800000805F9B34FB"


def service_key(uuid: Any) -> str | None:
    """The form in which the lists have a service: four digits where it has a number, else 32.

    None for what is no UUID, or a number of more than 16 bits: none was ever given out.
    """
    digits = str(uuid).strip().strip("{}").removeprefix("0x").replace("-", "").upper()
    if len(digits) == 32 and digits.endswith(_ON_THE_BASE):
        digits = digits[:8]
    if len(digits) == 8 and digits.startswith("0000"):
        digits = digits[4:]
    return digits if re.fullmatch(r"[0-9A-F]{4}|[0-9A-F]{32}", digits) else None


def _csv_rows(path: Path) -> list[dict[str, str]]:
    """Read a bounded local registry CSV; malformed files fail closed.

    Registry files can be user-supplied. Bound both bytes and rows so an
    accidentally huge or hostile file cannot exhaust memory during setup.
    This synchronous helper is called only by database construction in HA's
    executor (or by offline tests/tools).
    """
    try:
        if path.stat().st_size > MAX_REGISTRY_FILE_BYTES:
            _LOGGER.warning("Skipping oversized offline registry file: %s", path.name)
            return []
        rows: list[dict[str, str]] = []
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                if len(rows) >= MAX_REGISTRY_ROWS:
                    _LOGGER.warning("Truncating offline registry file at row limit: %s", path.name)
                    break
                rows.append(row)
        return rows
    except FileNotFoundError:
        return []
    except (OSError, csv.Error, UnicodeError) as err:
        _LOGGER.warning("Unable to load offline registry file %s: %s", path.name, err)
        return []


@dataclass(slots=True)
class OfflineRegistry:
    oui: dict[str, dict[str, str]]
    company_ids: dict[int, dict[str, str]]
    service_uuids: dict[str, dict[str, str]]
    # The prefixes of ``oui`` by how many digits of an address they decide, the most
    # first: a record is looked up a few times, however long the lists are.
    _by_length: list[tuple[int, dict[str, dict[str, str]]]] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        by_length: dict[int, dict[str, dict[str, str]]] = {}
        # Where two lists have the same prefix, the one with more bits or digits counts.
        for prefix in sorted(
            self.oui, key=lambda p: (int(self.oui[p]["bits"]), len(p)), reverse=True
        ):
            data = self.oui[prefix]
            bits = int(data["bits"])
            if 1 <= bits <= 48:
                digits = (bits + 3) // 4
                # Some lists fill a prefix up to a whole address.
                decides = prefix[:digits] if len(prefix) == 12 else prefix.zfill(digits)
                by_length.setdefault(digits, {}).setdefault(decides, data)
        self._by_length = sorted(by_length.items(), reverse=True)

    @classmethod
    def load(
        cls,
        directory: Path | None = None,
        custom_directory: Path | None = None,
        extra_lists: list[dict[str, Any]] | None = None,
    ) -> OfflineRegistry:
        primary = Path(directory) if directory else Path(__file__).parent / "data"
        # Custom registry files override shipped rows but never require network access.
        dirs = [primary]
        if custom_directory and Path(custom_directory).resolve() != primary.resolve():
            dirs.append(Path(custom_directory))
        oui: dict[str, dict[str, str]] = {}
        # Tens of thousands of prefixes belong to a few makers with many: one entry for each
        # maker and length is half the memory.
        makers: dict[tuple[str, ...], dict[str, str]] = {}
        companies: dict[int, dict[str, str]] = {}
        services: dict[str, dict[str, str]] = {}
        for folder in dirs:
            for row in _csv_rows(folder / "ieee_oui.csv"):
                prefix = re.sub(r"[^0-9A-Fa-f]", "", row.get("prefix", "")).upper()
                bits = row.get("bits") or str(len(prefix) * 4)
                if prefix and prefix.isalnum() and prefix.isascii() and prefix not in {"0"}:
                    try:
                        bit_count = int(bits)
                    except ValueError:
                        continue
                    if 24 <= bit_count <= 36 and bit_count <= len(prefix) * 4:
                        maker = {
                            "vendor": (row.get("vendor") or "").strip(),
                            "registry": (
                                row.get("registry") or _BLOCKS.get(bit_count, "IEEE")
                            ).strip(),
                            "updated_at": (row.get("updated_at") or "").strip(),
                            "bits": str(bit_count),
                        }
                        oui[prefix] = makers.setdefault(tuple(maker.values()), maker)
            for row in _csv_rows(folder / "bluetooth_company_ids.csv"):
                raw = row.get("company_id", "").strip()
                try:
                    if raw.lower().startswith("0x"):
                        identifier = int(raw, 16)
                    elif re.fullmatch(r"[0-9]+", raw):
                        identifier = int(raw, 10)
                    else:
                        identifier = int(raw, 16)
                except ValueError:
                    continue
                if 0 <= identifier <= 0xFFFF:
                    companies[identifier] = {
                        "name": row.get("name", "").strip(),
                        "registry": row.get("registry", "Bluetooth SIG").strip(),
                        "updated_at": row.get("updated_at", "").strip(),
                    }
            for row in _csv_rows(folder / "bluetooth_service_uuids.csv"):
                if uuid := service_key(row.get("uuid", "")):
                    services[uuid] = {
                        "name": row.get("name", "").strip(),
                        "registry": row.get("registry", "Bluetooth SIG").strip(),
                        "updated_at": row.get("updated_at", "").strip(),
                    }
        # Remotely managed lists are validated and cached before reaching this
        # synchronous loader. They supplement shipped data; manually installed
        # CSV files in the local registry directory remain the more trusted
        # override because they were loaded above.
        for source in extra_lists or []:
            if not isinstance(source, dict) or not source.get("enabled", True):
                continue
            kind = source.get("kind")
            rows = source.get("entries")
            if not isinstance(rows, list):
                continue
            if kind == "ieee_oui":
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    prefix = re.sub(r"[^0-9A-Fa-f]", "", str(row.get("prefix", ""))).upper()
                    try:
                        bit_count = int(row.get("bits") or len(prefix) * 4)
                    except (TypeError, ValueError):
                        continue
                    if prefix and 24 <= bit_count <= 36 and bit_count <= len(prefix) * 4:
                        oui[prefix] = {
                            "vendor": str(row.get("vendor", "")).strip(),
                            "registry": str(row.get("registry", "Custom lookup")).strip(),
                            "updated_at": str(row.get("updated_at", "")).strip(),
                            "bits": str(bit_count),
                        }
            elif kind == "bluetooth_company_ids":
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    raw = str(row.get("company_id", "")).strip()
                    try:
                        identifier = int(raw, 16) if raw.lower().startswith("0x") else int(raw, 10)
                    except ValueError:
                        continue
                    if 0 <= identifier <= 0xFFFF:
                        companies[identifier] = {
                            "name": str(row.get("name", "")).strip(),
                            "registry": str(row.get("registry", "Custom lookup")).strip(),
                            "updated_at": str(row.get("updated_at", "")).strip(),
                        }
            elif kind == "bluetooth_service_uuids":
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    if uuid := service_key(row.get("uuid", "")):
                        services[uuid] = {
                            "name": str(row.get("name", "")).strip(),
                            "registry": str(row.get("registry", "Custom lookup")).strip(),
                            "updated_at": str(row.get("updated_at", "")).strip(),
                        }
        return cls(oui, companies, services)

    def lookup_vendor(self, address: Any) -> dict[str, Any]:
        compact, local, multicast = normalise_address(address)
        if not compact:
            return {
                "vendor_name": None,
                "vendor_prefix": None,
                "vendor_registry": None,
                "address_flags": json.dumps({"locally_administered": False, "multicast": False}),
            }
        if local or multicast:
            return {
                "vendor_name": None,
                "vendor_prefix": None,
                "vendor_registry": None,
                "address_flags": json.dumps(
                    {"locally_administered": local, "multicast": multicast}
                ),
            }
        matched = None
        for digits, prefixes in self._by_length:
            if data := prefixes.get(compact[:digits]):
                matched = (compact[:digits], data)
                break
        if not matched:
            return {
                "vendor_name": None,
                "vendor_prefix": None,
                "vendor_registry": None,
                "address_flags": json.dumps(
                    {"locally_administered": local, "multicast": multicast}
                ),
            }
        prefix, data = matched
        return {
            "vendor_name": data["vendor"] or None,
            "vendor_prefix": prefix,
            "vendor_registry": data["registry"],
            "address_flags": json.dumps({"locally_administered": local, "multicast": multicast}),
        }

    def lookup_company(self, value: Any) -> tuple[str | None, str | None]:
        raw = str(value or "").strip()
        if not raw:
            return None, None
        try:
            if raw.lower().startswith("0x"):
                identifier = int(raw, 16)
            elif re.fullmatch(r"[0-9]+", raw):
                identifier = int(raw, 10)
            else:
                identifier = int(raw, 16)
        except ValueError:
            return None, None
        if not 0 <= identifier <= 0xFFFF:  # a company has a number of 16 bits
            return None, None
        record = self.company_ids.get(identifier)
        return (record["name"], f"{identifier:04X}") if record else (None, f"{identifier:04X}")

    def lookup_services(self, value: Any) -> str:
        """The first services of a record with their names, as JSON."""
        if not value:
            return "[]"
        if isinstance(value, list):
            values = value
        else:
            raw = str(value).strip()[:_SERVICES_READ]
            parsed = json_text.read(raw)
            if parsed is None:
                values = re.split(r"[,;\s]+", raw)
            else:
                values = parsed if isinstance(parsed, list) else [parsed]
        found = []
        for item in values[:MAX_SERVICES]:
            uuid = str(item).strip().lower()[:_MAX_SERVICE_UUID].strip()
            if not uuid:
                continue
            rec = self.service_uuids.get(service_key(uuid) or "")
            found.append(
                {
                    "uuid": uuid,
                    "name": rec["name"] if rec else None,
                    "registry": rec["registry"] if rec else None,
                }
            )
        return json_text.write(found)


@lru_cache(maxsize=8)
def get_default_registry() -> OfflineRegistry:
    return OfflineRegistry.load()
