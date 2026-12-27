"""Capability dispatcher tests (ADR-0021 / 0025 / 0026, DEV-00).

Cover resolution order, per-transport refusal, the intrusive-capability
interlock gating, and routing to the bound session.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import pytest

from biscuit_bridge.platform import ids
from biscuit_bridge.platform.dispatcher import Dispatcher, Interlocks, Source
from biscuit_bridge.platform.errors import CommandError
from biscuit_bridge.platform.registry import Device, Endpoint, Registry


class FakeSession:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Mapping[str, str]]] = []
        self.stops = 0

    async def send(self, capability: str, args: Mapping[str, str]) -> None:
        self.sent.append((capability, args))

    async def stop(self) -> None:
        self.stops += 1


def _device(transport: str = "serial", *, enabled: bool = True) -> Device:
    return Device(
        device_id=ids.new_device_id(),
        label="dev",
        adapter="fakefw",
        endpoint=Endpoint(transport=transport, locator="/dev/x"),
        created_at="2026-01-01T00:00:00Z",
        enabled=enabled,
    )


def _registry(tmp_path, *devices: Device) -> Registry:
    return Registry(tmp_path / "devices.json", list(devices))


def _all_interlocks() -> Interlocks:
    return Interlocks(terms_accepted=True, attacks_enabled=True, attested=True)


def _dispatch(disp: Dispatcher, device_id: str, capability: str, **kw) -> None:
    asyncio.run(disp.dispatch(device_id, capability, {}, **kw))


# -- resolution order --------------------------------------------------------


def test_unknown_device(tmp_path) -> None:
    disp = Dispatcher(_registry(tmp_path))
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, ids.new_device_id(), "wifi.scan.all")
    assert ei.value.code == "device_not_found"


def test_disabled_device(tmp_path) -> None:
    dev = _device(enabled=False)
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, FakeSession(), frozenset({"wifi.scan.all"}))
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, dev.device_id, "wifi.scan.all")
    assert ei.value.code == "device_not_found"


def test_unknown_capability(tmp_path) -> None:
    dev = _device()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, FakeSession(), frozenset())
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, dev.device_id, "wifi.scan.nonsense")
    assert ei.value.code == "unknown_capability"


def test_no_session_bound(tmp_path) -> None:
    dev = _device()
    disp = Dispatcher(_registry(tmp_path, dev))
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, dev.device_id, "wifi.scan.all")
    assert ei.value.code == "device_not_ready"


def test_capability_not_offered(tmp_path) -> None:
    dev = _device()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, FakeSession(), frozenset({"ble.scan"}))
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, dev.device_id, "wifi.scan.all")
    assert ei.value.code == "not_offered"


# -- per-transport routing (ADR-0025) ----------------------------------------


def test_bt_classic_refused_on_proxy(tmp_path) -> None:
    dev = _device(transport="proxy")
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, FakeSession(), frozenset({"bt.classic.scan"}))
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, dev.device_id, "bt.classic.scan")
    assert ei.value.code == "capability_unavailable_on_transport"


def test_bt_classic_allowed_on_serial(tmp_path) -> None:
    dev = _device(transport="serial")
    session = FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, session, frozenset({"bt.classic.scan"}))
    _dispatch(disp, dev.device_id, "bt.classic.scan")
    assert session.sent == [("bt.classic.scan", {})]


# -- gating by risk class ----------------------------------------------------


def test_passive_passes_without_interlocks(tmp_path) -> None:
    dev = _device()
    session = FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, session, frozenset({"wifi.scan.all"}))
    _dispatch(disp, dev.device_id, "wifi.scan.all")
    assert session.sent == [("wifi.scan.all", {})]


def test_active_passes_without_interlocks(tmp_path) -> None:
    dev = _device()
    session = FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, session, frozenset({"net.port.scan"}))
    _dispatch(disp, dev.device_id, "net.port.scan")
    assert session.sent == [("net.port.scan", {})]


def test_intrusive_refused_over_mqtt(tmp_path) -> None:
    dev = _device()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, FakeSession(), frozenset({"wifi.attack.deauth"}))
    with pytest.raises(CommandError) as ei:
        _dispatch(
            disp,
            dev.device_id,
            "wifi.attack.deauth",
            source=Source.MQTT,
            confirm=True,
            interlocks=_all_interlocks(),
        )
    assert ei.value.code == "attack_not_accepted_over_mqtt"


def test_intrusive_interlock_ladder(tmp_path) -> None:
    dev = _device()
    session = FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, session, frozenset({"wifi.attack.deauth"}))
    cap = "wifi.attack.deauth"

    def run(**kw) -> str:
        with pytest.raises(CommandError) as ei:
            _dispatch(disp, dev.device_id, cap, **kw)
        return ei.value.code

    assert run(interlocks=Interlocks()) == "terms_not_accepted"
    assert run(interlocks=Interlocks(terms_accepted=True)) == "attacks_disabled"
    assert run(interlocks=Interlocks(terms_accepted=True, attacks_enabled=True)) == "not_attested"
    assert run(interlocks=_all_interlocks()) == "attack_requires_confirm"
    # All interlocks closed and a per-invocation confirm: it goes through.
    _dispatch(disp, dev.device_id, cap, confirm=True, interlocks=_all_interlocks())
    assert session.sent == [(cap, {})]


# -- routing and bindings ----------------------------------------------------


def test_dispatch_forwards_args(tmp_path) -> None:
    dev = _device()
    session = FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, session, frozenset({"ble.scan"}))
    asyncio.run(disp.dispatch(dev.device_id, "ble.scan", {"type": "all"}))
    assert session.sent == [("ble.scan", {"type": "all"})]


def test_bind_unbind_and_bound(tmp_path) -> None:
    dev = _device()
    disp = Dispatcher(_registry(tmp_path, dev))
    assert disp.bound == ()
    disp.bind(dev.device_id, FakeSession(), frozenset({"ble.scan"}))
    assert disp.bound == (dev.device_id,)
    disp.unbind(dev.device_id)
    assert disp.bound == ()
    disp.unbind(dev.device_id)  # idempotent, no raise
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, dev.device_id, "ble.scan")
    assert ei.value.code == "device_not_ready"


# -- stopping ----------------------------------------------------------------


def test_a_stop_needs_no_capability_and_no_interlock(tmp_path) -> None:
    """Whatever runs on a device, ending it is never refused."""
    dev = _device()
    session = FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev))
    disp.bind(dev.device_id, session, frozenset())
    asyncio.run(disp.stop(dev.device_id))
    assert session.stops == 1


def test_a_stop_needs_only_a_session(tmp_path) -> None:
    dev = _device(enabled=False)
    session = FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev))
    with pytest.raises(CommandError) as ei:
        asyncio.run(disp.stop(dev.device_id))
    assert ei.value.code == "device_not_ready"
    disp.bind(dev.device_id, session, frozenset())
    asyncio.run(disp.stop(dev.device_id))
    assert session.stops == 1
