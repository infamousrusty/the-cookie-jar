"""Device registry (contract v1, ADR-P02 / 0019).

The registry is the persistent list of *managed* devices — serial firmwares
bound by the operator. Each has an opaque device id (never a MAC or serial),
a human label, its adapter and endpoint, and an enabled flag.

Storage is ``/data/devices.json``, schema-versioned and written atomically
(temp + fsync + rename + directory fsync), the same durability pattern the
receiver uses. Two fail-safe findings protect the operator's data:

* ``REG-01`` — the file declares a newer schema version than this build
  understands: the registry loads **read-only** and is never rewritten, so a
  downgrade cannot truncate a newer file.
* ``REG-02`` — the file is corrupt: it is moved aside to
  ``devices.json.corrupt-<ts>`` and an empty registry starts, so a single bad
  write never loses the file silently.

The BLE Biscuit is **not** stored here (its connect-by-address UX is
preserved); it runs as an ephemeral session.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from .ids import is_device_id, new_device_id

REGISTRY_VERSION = 1
DEFAULT_PATH = Path("/data/devices.json")

LABEL_MAX_CHARS = 64

FINDING_NEWER_SCHEMA = "REG-01"
FINDING_CORRUPT = "REG-02"


@dataclass(frozen=True, slots=True)
class Endpoint:
    """Where a device is reached. ``locator`` is sensitive and never logged."""

    transport: str
    locator: str
    usb: str | None = None

    def __post_init__(self) -> None:
        if not self.transport:
            raise ValueError("endpoint transport is required")
        if not self.locator:
            raise ValueError("endpoint locator is required")


@dataclass(frozen=True, slots=True)
class Device:
    """One registered managed device."""

    device_id: str
    label: str
    adapter: str
    endpoint: Endpoint
    created_at: str
    enabled: bool = True

    def __post_init__(self) -> None:
        if not is_device_id(self.device_id):
            raise ValueError("device_id is malformed")
        if not self.label or len(self.label) > LABEL_MAX_CHARS:
            raise ValueError(f"label must be 1..{LABEL_MAX_CHARS} characters")
        if not self.adapter:
            raise ValueError("adapter is required")

    def redacted(self) -> dict[str, Any]:
        """A log-safe view with the locator removed."""
        return {
            "device_id": self.device_id,
            "label": self.label,
            "adapter": self.adapter,
            "transport": self.endpoint.transport,
            "enabled": self.enabled,
        }


def _utcnow_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _fsync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_json_atomic(path: Path, data: Any) -> None:
    """Write ``data`` as JSON 0600, durable against a crash at any point."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        if temporary.exists():  # pragma: no cover - defensive: replace() normally consumes it
            temporary.unlink(missing_ok=True)


class Registry:
    """An in-memory view of the device registry, loaded from a JSON file.

    ``mode`` is ``"normal"`` or ``"read_only"``. In read-only mode (a newer
    on-disk schema) mutating methods raise :class:`RuntimeError` and the file
    is never rewritten.
    """

    __slots__ = ("_devices", "_path", "findings", "mode")

    def __init__(
        self,
        path: Path,
        devices: list[Device] | None = None,
        *,
        mode: str = "normal",
        findings: list[str] | None = None,
    ) -> None:
        self._path = path
        self._devices: dict[str, Device] = {d.device_id: d for d in (devices or [])}
        self.mode = mode
        self.findings: list[str] = list(findings or [])

    # -- loading --------------------------------------------------------------

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> Registry:
        if not path.exists():
            return cls(path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return cls._quarantine(path)
        if not isinstance(raw, dict):
            return cls._quarantine(path)
        version = raw.get("version")
        if not isinstance(version, int) or version > REGISTRY_VERSION:
            # Newer (or unparseable) schema: do not rewrite it.
            devices = cls._parse_devices(raw.get("devices", []))
            return cls(path, devices, mode="read_only", findings=[FINDING_NEWER_SCHEMA])
        return cls(path, cls._parse_devices(raw.get("devices", [])))

    @classmethod
    def _quarantine(cls, path: Path) -> Registry:
        aside = path.with_name(f"{path.name}.corrupt-{int(time.time())}")
        try:
            os.replace(path, aside)
        except OSError:  # pragma: no cover - defensive: quarantine is best-effort
            pass
        return cls(path, findings=[FINDING_CORRUPT])

    @staticmethod
    def _parse_devices(items: Any) -> list[Device]:
        devices: list[Device] = []
        if not isinstance(items, list):
            return devices
        for item in items:
            try:
                endpoint = Endpoint(
                    transport=str(item["endpoint"]["transport"]),
                    locator=str(item["endpoint"]["locator"]),
                    usb=item["endpoint"].get("usb"),
                )
                devices.append(
                    Device(
                        device_id=str(item["device_id"]),
                        label=str(item["label"]),
                        adapter=str(item["adapter"]),
                        endpoint=endpoint,
                        created_at=str(item.get("created_at", "")),
                        enabled=bool(item.get("enabled", True)),
                    )
                )
            except (KeyError, TypeError, ValueError):
                # Skip a single malformed entry rather than failing the load.
                continue
        return devices

    # -- reading --------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._devices)

    def __contains__(self, device_id: object) -> bool:
        return device_id in self._devices

    def get(self, device_id: str) -> Device | None:
        return self._devices.get(device_id)

    def devices(self) -> list[Device]:
        return sorted(self._devices.values(), key=lambda d: d.created_at)

    # -- mutating -------------------------------------------------------------

    def _require_writable(self) -> None:
        if self.mode != "normal":
            raise RuntimeError(f"registry is {self.mode}; refusing to write")

    def add(self, *, label: str, adapter: str, endpoint: Endpoint, enabled: bool = True) -> Device:
        """Register a new device with a freshly minted id, and persist."""
        self._require_writable()
        device = Device(
            device_id=new_device_id(),
            label=label,
            adapter=adapter,
            endpoint=endpoint,
            created_at=_utcnow_iso(),
            enabled=enabled,
        )
        self._devices[device.device_id] = device
        self.save()
        return device

    def set_enabled(self, device_id: str, enabled: bool) -> Device:
        self._require_writable()
        current = self._devices[device_id]
        updated = replace(current, enabled=enabled)
        self._devices[device_id] = updated
        self.save()
        return updated

    def remove(self, device_id: str) -> None:
        self._require_writable()
        if self._devices.pop(device_id, None) is not None:
            self.save()

    def save(self) -> None:
        self._require_writable()
        payload = {
            "version": REGISTRY_VERSION,
            "devices": [
                {
                    "device_id": d.device_id,
                    "label": d.label,
                    "adapter": d.adapter,
                    "endpoint": {k: v for k, v in asdict(d.endpoint).items() if v is not None},
                    "created_at": d.created_at,
                    "enabled": d.enabled,
                }
                for d in self.devices()
            ],
        }
        _write_json_atomic(self._path, payload)
