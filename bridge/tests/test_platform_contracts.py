"""Unit tests for the frozen platform contracts (PR-01 / DEV-00)."""

from __future__ import annotations

import dataclasses

import pytest

from biscuit_bridge.platform import (
    CAPABILITIES,
    CapabilityClass,
    CommandError,
    Envelope,
    LiveObservation,
    capability,
    capability_class,
    ids,
    is_capability_id,
    is_device_id,
    is_error_code,
    is_ulid,
    new_device_id,
    new_ulid,
)
from biscuit_bridge.platform.capabilities import CAPABILITY_ID_RE, _cap
from biscuit_bridge.platform.details import DETAILS
from biscuit_bridge.platform.details.ieee802154 import Ieee802154Detail
from biscuit_bridge.platform.errors import ERROR_CODES
from biscuit_bridge.platform.observation import KINDS

# --- ids ---------------------------------------------------------------------


def test_device_id_format_and_entropy() -> None:
    seen = {new_device_id() for _ in range(1000)}
    assert len(seen) == 1000  # no collisions at 128 bits
    for value in seen:
        assert is_device_id(value)
        assert value.startswith("d_") and len(value) == 28


@pytest.mark.parametrize(
    "value",
    ["", "d_short", "x_" + "A" * 26, "d_" + "I" * 26, "d_" + "a" * 26, "d_" + "A" * 25],
)
def test_bad_device_ids_rejected(value: str) -> None:
    assert not is_device_id(value)


@pytest.mark.parametrize("more", ["\n", " ", "\r\n", "\x00", "A"])
def test_a_name_with_something_behind_it_is_another(more: str) -> None:
    assert not is_device_id(new_device_id() + more)
    assert not is_ulid(new_ulid() + more)
    assert not is_error_code("bad_value" + more)
    with pytest.raises(ValueError):
        _cap("wifi.scan" + more, CapabilityClass.PASSIVE, "")


def test_ulid_is_monotonic_and_sortable() -> None:
    values = [new_ulid() for _ in range(5000)]
    assert len(set(values)) == len(values)
    assert values == sorted(values), "ULIDs must be monotonically increasing"
    for value in values:
        assert is_ulid(value) and len(value) == 26


def test_ulid_timestamp_round_trips() -> None:
    u = new_ulid()
    ts = ids.ulid_timestamp_ms(u)
    assert ts > 0
    with pytest.raises(ValueError):
        ids.ulid_timestamp_ms("not-a-ulid")


# --- error codes -------------------------------------------------------------


def test_every_error_code_matches_grammar() -> None:
    for code in ERROR_CODES:
        assert is_error_code(code), code


def test_command_error_requires_known_code() -> None:
    err = CommandError("rate_limited")
    assert err.code == "rate_limited"
    with pytest.raises(ValueError):
        CommandError("Not A Code")
    with pytest.raises(ValueError):
        CommandError("totally_unknown_code")


# --- capabilities ------------------------------------------------------------


def test_capability_ids_well_formed_and_unique() -> None:
    ids_seen = [c.id for c in CAPABILITIES]
    assert len(ids_seen) == len(set(ids_seen))
    for cid in ids_seen:
        assert CAPABILITY_ID_RE.fullmatch(cid), cid
        assert is_capability_id(cid)


def test_capability_classes_present() -> None:
    assert capability_class("wifi.scan.all") is CapabilityClass.PASSIVE
    assert capability_class("net.port.scan") is CapabilityClass.ACTIVE
    assert capability_class("wifi.attack.deauth") is CapabilityClass.INTRUSIVE
    assert capability("ble.scan").params == ("type",)
    with pytest.raises(KeyError):
        capability_class("no.such.capability")


# --- envelope ----------------------------------------------------------------


def _envelope(**overrides) -> Envelope:
    base = {
        "event_id": new_ulid(),
        "type": "observation",
        "ts": "2026-12-16T12:00:00.123Z",
        "device_id": new_device_id(),
        "adapter": "biscuit",
        "transport": "ble",
    }
    return Envelope(**{**base, **overrides})


def test_valid_envelope_round_trips() -> None:
    e = _envelope(payload={"k": 1})
    d = e.to_dict()
    assert d["v"] == 1 and d["type"] == "observation" and d["payload"] == {"k": 1}
    assert d["correlation_id"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"event_id": "not-a-ulid"},
        {"type": "nope"},
        {"device_id": "bad"},
        {"adapter": ""},
        {"transport": ""},
        {"correlation_id": 123},
        {"payload": 5},
        {"v": 2},
    ],
)
def test_bad_envelopes_rejected(overrides: dict) -> None:
    with pytest.raises(CommandError):
        _envelope(**overrides)


def test_malformed_capability_id_rejected() -> None:
    from biscuit_bridge.platform.capabilities import _cap

    with pytest.raises(ValueError):
        _cap("Bad.Id", CapabilityClass.PASSIVE, "x")
    with pytest.raises(ValueError):
        _cap("noseparator", CapabilityClass.PASSIVE, "x")


# --- observation -------------------------------------------------------------


def _obs(**overrides) -> LiveObservation:
    base = {
        "kind": "wifi_ap",
        "rx_ts": "2026-12-16T12:00:00.123Z",
        "device_id": new_device_id(),
        "adapter": "marauder",
        "id": "ap-1",
        "id_mode": "hashed",
    }
    return LiveObservation(**{**base, **overrides})


def test_valid_observation_round_trips() -> None:
    o = _obs(rssi=-67, channel=36, frequency_mhz=5180, ssid="home", lat=51.5, lon=-0.1)
    d = o.to_dict()
    assert d["v"] == 1 and d["kind"] == "wifi_ap" and d["rssi"] == -67


def test_valid_observation_with_all_optional_fields() -> None:
    o = _obs(
        kind="ble",
        dev_ts="2026-12-16T11:59:59.000Z",
        firmware="v1.7.52",
        name="Tile",
        security="open",
        ble_type="ibeacon",
        rssi=-80,
        frequency_mhz=2440,
        alt_m=12.5,
        accuracy_m=5.0,
        lat=0.0,
        lon=0.0,
        location_source="device_gnss",
        raw="DATA:BT:...",
    )
    d = o.to_dict()
    assert d["name"] == "Tile" and d["location_source"] == "device_gnss"
    assert d["dev_ts"] == "2026-12-16T11:59:59.000Z"


@pytest.mark.parametrize(
    "overrides",
    [
        {"kind": "radar"},
        {"id_mode": "secret"},
        {"rssi": 99},
        {"rssi": -200},
        {"channel": 0},
        {"channel": 999},
        {"lat": 100.0},
        {"lon": 200.0},
        {"ssid": "x" * 33},
        {"name": "a" * 65},
        {"security": "ctrl\x01char"},
        {"name": "cafe\u0301"},
        {"frequency_mhz": 0},
        {"raw": "y" * 513},
        {"location_source": "satellite"},
        {"device_id": "nope"},
        {"id": ""},
        {"v": 2},
    ],
)
def test_bad_observations_rejected(overrides: dict) -> None:
    with pytest.raises(CommandError):
        _obs(**overrides)


def test_raw_must_not_leak_pseudonymised_id() -> None:
    with pytest.raises(CommandError):
        _obs(id="AABBCC", id_mode="hashed", raw="device AABBCC seen")
    # raw mode may legitimately contain the raw id
    assert _obs(id="AABBCC", id_mode="raw", raw="device AABBCC seen").raw


# --- what only one kind has --------------------------------------------------


def _frame(**overrides) -> Ieee802154Detail:
    base = {"scope": "global", "frame_type": "data", "pan_id": "1A62", "link_quality": 200}
    return Ieee802154Detail(**{**base, **overrides})


def test_a_kind_with_a_record_of_its_own_always_has_it() -> None:
    seen = _obs(kind="ieee802154", id="1A62/0001", detail=_frame()).to_dict()
    assert seen["detail"] == {
        "scope": "global",
        "frame_type": "data",
        "pan_id": "1A62",
        "link_quality": 200,
        "secured": False,
    }
    assert _obs().to_dict()["detail"] is None
    with pytest.raises(CommandError):
        _obs(kind="ieee802154")
    with pytest.raises(CommandError):
        _obs(kind="wifi_ap", detail=_frame())
    with pytest.raises(CommandError):
        _obs(kind="ieee802154", detail=_frame().to_dict())


@pytest.mark.parametrize(
    "overrides",
    [
        {"scope": "local"},
        {"frame_type": "multipurpose"},
        {"pan_id": "1a62"},
        {"pan_id": "1A62\n"},
        {"pan_id": 0x1A62},
        {"scope": "network", "pan_id": None},
        {"link_quality": 256},
        {"link_quality": -1},
        {"link_quality": True},
        {"secured": 1},
    ],
)
def test_bad_802154_records_rejected(overrides: dict) -> None:
    with pytest.raises(CommandError):
        _frame(**overrides)


@pytest.mark.parametrize("kind", sorted(DETAILS))
def test_the_published_schema_of_a_record_has_its_fields(kind: str) -> None:
    record = DETAILS[kind]
    schema = record.schema()
    names = [field.name for field in dataclasses.fields(record)]
    assert record.kind == kind
    assert kind in KINDS
    assert list(schema["properties"]) == schema["required"] == names
    assert schema["additionalProperties"] is False
