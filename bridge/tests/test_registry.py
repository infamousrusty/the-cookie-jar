"""Device registry tests (contract v1, ADR-0019 / 0026, DEV-00).

Cover the durable round-trip, the two fail-safe findings (REG-01 newer schema,
REG-02 corrupt file), per-field validation, and the log-safe redaction.
"""

from __future__ import annotations

import json
import os
import stat

import pytest

from biscuit_bridge.platform import ids
from biscuit_bridge.platform.registry import (
    DEFAULT_PATH,
    FINDING_CORRUPT,
    FINDING_NEWER_SCHEMA,
    LABEL_MAX_CHARS,
    REGISTRY_VERSION,
    Device,
    Endpoint,
    Registry,
)


def _endpoint() -> Endpoint:
    return Endpoint(transport="serial", locator="/dev/serial/by-path/pci-x", usb="10c4:ea60")


# -- Endpoint / Device validation -------------------------------------------


def test_endpoint_requires_transport_and_locator() -> None:
    with pytest.raises(ValueError):
        Endpoint(transport="", locator="/dev/x")
    with pytest.raises(ValueError):
        Endpoint(transport="serial", locator="")


def test_device_rejects_bad_id() -> None:
    with pytest.raises(ValueError, match="device_id"):
        Device(
            device_id="not-an-id",
            label="x",
            adapter="marauder",
            endpoint=_endpoint(),
            created_at="2026-01-01T00:00:00Z",
        )


def test_device_rejects_empty_and_oversized_label() -> None:
    did = ids.new_device_id()
    for bad in ("", "x" * (LABEL_MAX_CHARS + 1)):
        with pytest.raises(ValueError, match="label"):
            Device(
                device_id=did,
                label=bad,
                adapter="marauder",
                endpoint=_endpoint(),
                created_at="2026-01-01T00:00:00Z",
            )


def test_device_rejects_empty_adapter() -> None:
    with pytest.raises(ValueError, match="adapter"):
        Device(
            device_id=ids.new_device_id(),
            label="x",
            adapter="",
            endpoint=_endpoint(),
            created_at="2026-01-01T00:00:00Z",
        )


def test_redacted_omits_locator() -> None:
    device = Device(
        device_id=ids.new_device_id(),
        label="Shed Marauder",
        adapter="marauder",
        endpoint=_endpoint(),
        created_at="2026-01-01T00:00:00Z",
    )
    view = device.redacted()
    assert "locator" not in view
    assert "/dev/serial" not in json.dumps(view)
    assert view["transport"] == "serial"
    assert view["label"] == "Shed Marauder"


# -- load / defaults ---------------------------------------------------------


def test_default_path_is_data_devices_json() -> None:
    assert DEFAULT_PATH.as_posix() == "/data/devices.json"


def test_load_missing_file_is_empty_and_writable(tmp_path) -> None:
    reg = Registry.load(tmp_path / "devices.json")
    assert len(reg) == 0
    assert reg.mode == "normal"
    assert reg.findings == []


# -- add / persist / round-trip ----------------------------------------------


def test_add_persists_and_round_trips(tmp_path) -> None:
    path = tmp_path / "devices.json"
    reg = Registry.load(path)
    device = reg.add(label="Shed", adapter="marauder", endpoint=_endpoint())
    assert ids.is_device_id(device.device_id)
    assert device.device_id in reg
    assert path.exists()

    reloaded = Registry.load(path)
    assert len(reloaded) == 1
    got = reloaded.get(device.device_id)
    assert got is not None
    assert got.label == "Shed"
    assert got.endpoint.locator == "/dev/serial/by-path/pci-x"
    assert got.endpoint.usb == "10c4:ea60"


def test_a_device_is_saved_where_a_directory_cannot_be_opened(tmp_path, monkeypatch) -> None:
    really_open = os.open

    def on_windows(path, *how):
        if os.path.isdir(path):
            raise PermissionError(13, "Permission denied")
        return really_open(path, *how)

    monkeypatch.delattr(os, "O_DIRECTORY")
    monkeypatch.setattr(os, "open", on_windows)
    path = tmp_path / "devices.json"
    device = Registry.load(path).add(label="Shed", adapter="marauder", endpoint=_endpoint())
    assert device.device_id in Registry.load(path)


def test_written_file_is_0600(tmp_path) -> None:
    path = tmp_path / "devices.json"
    reg = Registry.load(path)
    reg.add(label="Shed", adapter="marauder", endpoint=_endpoint())
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == 0o600


def test_saved_payload_matches_schema_version(tmp_path) -> None:
    path = tmp_path / "devices.json"
    reg = Registry.load(path)
    reg.add(label="Shed", adapter="marauder", endpoint=_endpoint())
    raw = json.loads(path.read_text())
    assert raw["version"] == REGISTRY_VERSION
    entry = raw["devices"][0]
    assert set(entry) == {
        "device_id",
        "label",
        "adapter",
        "endpoint",
        "created_at",
        "enabled",
    }
    # usb present when set; the None case is dropped from the endpoint object.
    assert entry["endpoint"]["usb"] == "10c4:ea60"


def test_endpoint_without_usb_omits_the_key(tmp_path) -> None:
    path = tmp_path / "devices.json"
    reg = Registry.load(path)
    reg.add(
        label="Pager",
        adapter="bruce",
        endpoint=Endpoint(transport="serial", locator="/dev/ttyACM0"),
    )
    entry = json.loads(path.read_text())["devices"][0]
    assert "usb" not in entry["endpoint"]


def test_set_enabled_and_remove(tmp_path) -> None:
    path = tmp_path / "devices.json"
    reg = Registry.load(path)
    device = reg.add(label="Shed", adapter="marauder", endpoint=_endpoint())
    updated = reg.set_enabled(device.device_id, False)
    assert updated.enabled is False
    assert reg.get(device.device_id).enabled is False

    reg.remove(device.device_id)
    assert device.device_id not in reg
    assert len(Registry.load(path)) == 0


def test_remove_unknown_id_is_a_noop(tmp_path) -> None:
    path = tmp_path / "devices.json"
    reg = Registry.load(path)
    reg.remove(ids.new_device_id())  # no raise, no file
    assert not path.exists()


def test_devices_sorted_by_created_at(tmp_path) -> None:
    path = tmp_path / "devices.json"
    reg = Registry(
        path,
        [
            Device(
                device_id=ids.new_device_id(),
                label="late",
                adapter="a",
                endpoint=_endpoint(),
                created_at="2026-02-01T00:00:00Z",
            ),
            Device(
                device_id=ids.new_device_id(),
                label="early",
                adapter="a",
                endpoint=_endpoint(),
                created_at="2026-01-01T00:00:00Z",
            ),
        ],
    )
    assert [d.label for d in reg.devices()] == ["early", "late"]


# -- REG-01 newer schema -----------------------------------------------------


def test_newer_schema_is_read_only(tmp_path) -> None:
    path = tmp_path / "devices.json"
    did = ids.new_device_id()
    path.write_text(
        json.dumps(
            {
                "version": REGISTRY_VERSION + 1,
                "devices": [
                    {
                        "device_id": did,
                        "label": "future",
                        "adapter": "a",
                        "endpoint": {"transport": "serial", "locator": "/dev/x"},
                        "created_at": "2026-01-01T00:00:00Z",
                        "enabled": True,
                    }
                ],
            }
        )
    )
    reg = Registry.load(path)
    assert reg.mode == "read_only"
    assert reg.findings == [FINDING_NEWER_SCHEMA]
    assert len(reg) == 1  # still readable
    with pytest.raises(RuntimeError, match="read_only"):
        reg.add(label="x", adapter="a", endpoint=_endpoint())
    with pytest.raises(RuntimeError):
        reg.set_enabled(did, False)
    with pytest.raises(RuntimeError):
        reg.remove(did)
    with pytest.raises(RuntimeError):
        reg.save()


def test_non_integer_version_is_read_only(tmp_path) -> None:
    path = tmp_path / "devices.json"
    path.write_text(json.dumps({"version": "one", "devices": []}))
    reg = Registry.load(path)
    assert reg.mode == "read_only"
    assert reg.findings == [FINDING_NEWER_SCHEMA]


# -- REG-02 corruption -------------------------------------------------------


def test_corrupt_file_is_quarantined(tmp_path) -> None:
    path = tmp_path / "devices.json"
    path.write_text("{ this is not json")
    reg = Registry.load(path)
    assert reg.findings == [FINDING_CORRUPT]
    assert len(reg) == 0
    assert not path.exists()
    aside = list(tmp_path.glob("devices.json.corrupt-*"))
    assert len(aside) == 1


def test_non_object_json_is_quarantined(tmp_path) -> None:
    path = tmp_path / "devices.json"
    path.write_text(json.dumps([1, 2, 3]))
    reg = Registry.load(path)
    assert reg.findings == [FINDING_CORRUPT]
    assert list(tmp_path.glob("devices.json.corrupt-*"))


def test_malformed_entry_is_skipped_not_fatal(tmp_path) -> None:
    path = tmp_path / "devices.json"
    good = ids.new_device_id()
    path.write_text(
        json.dumps(
            {
                "version": REGISTRY_VERSION,
                "devices": [
                    {"device_id": "bad", "label": "x", "adapter": "a"},  # dropped
                    {
                        "device_id": good,
                        "label": "ok",
                        "adapter": "a",
                        "endpoint": {"transport": "serial", "locator": "/dev/x"},
                        "created_at": "2026-01-01T00:00:00Z",
                        "enabled": True,
                    },
                ],
            }
        )
    )
    reg = Registry.load(path)
    assert reg.mode == "normal"
    assert len(reg) == 1
    assert reg.get(good) is not None


def test_devices_key_not_a_list_loads_empty(tmp_path) -> None:
    path = tmp_path / "devices.json"
    path.write_text(json.dumps({"version": REGISTRY_VERSION, "devices": {}}))
    reg = Registry.load(path)
    assert reg.mode == "normal"
    assert len(reg) == 0
