"""Capability dispatcher tests (ADR-0021 / 0025 / 0026 / 0070).

Cover resolution order, per-transport refusal, the gating by risk class, routing to
the bound session, what gets on record, and how many commands a device is given.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from concurrent.futures import Future
from typing import Any

import pytest

from biscuit_bridge import audit
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.dispatcher import AT_ONCE, Dispatcher, Interlocks, Source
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


class Log:
    """Takes records like the audit log. ``disk`` is what it says of each; ``None``: nothing yet."""

    def __init__(self, disk: bool | None = True) -> None:
        self.disk = disk
        self.records: list[dict[str, Any]] = []

    def __call__(self, entry: dict[str, Any]) -> Future[bool]:
        self.records.append(entry)
        written: Future[bool] = Future()
        if self.disk is not None:
            written.set_result(self.disk)
        return written

    def came_to(self) -> list[tuple[str, str]]:
        return [(entry["event"], entry["detail"]) for entry in self.records]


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


def test_active_passes_without_interlocks_in_the_interface_only(tmp_path) -> None:
    dev = _device()
    session, log = FakeSession(), Log()
    disp = Dispatcher(_registry(tmp_path, dev), log)
    disp.bind(dev.device_id, session, frozenset({"net.port.scan"}))
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, dev.device_id, "net.port.scan", source=Source.MQTT)
    assert ei.value.code == "not_accepted_over_mqtt"
    assert session.sent == []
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
    disp = Dispatcher(_registry(tmp_path, dev), Log())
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


# -- the audit log (docs/audit-log.md) ---------------------------------------

ACTIVE = "net.port.scan"
ATTACK = "wifi.attack.deauth"
ALLOWED = {"confirm": True, "interlocks": Interlocks(True, True, True)}


def _ready(tmp_path, log: Log | None, session: FakeSession | None = None):
    dev, session = _device(), session or FakeSession()
    disp = Dispatcher(_registry(tmp_path, dev), log)
    disp.bind(dev.device_id, session, frozenset({ACTIVE, ATTACK, "ble.scan"}))
    return disp, dev.device_id, session


def test_a_command_is_on_record_before_and_after_it_is_sent(tmp_path) -> None:
    log = Log()
    disp, device, session = _ready(tmp_path, log)
    asked = {"target": "192.0.2.1", "ports": "22"}
    asyncio.run(disp.dispatch(device, ACTIVE, asked, user="a" * 32))
    assert session.sent == [(ACTIVE, asked)]
    attempt, sent = log.records
    assert (attempt["event"], sent["event"]) == ("attempt", "sent")
    assert attempt["id"] == sent["id"]
    about = ("command", "class", "source", "user", "device", "frame")
    assert [sent[name] for name in about] == [
        ACTIVE,
        "active",
        "interface",
        "a" * 32,
        "/dev/x",
        "net.port.scan target=192.0.2.1 ports=22",
    ]


def test_a_scan_that_only_listens_and_a_stop_are_not_on_record(tmp_path) -> None:
    log = Log()
    disp, device, _session = _ready(tmp_path, log)
    _dispatch(disp, device, "ble.scan")
    asyncio.run(disp.stop(device))
    with pytest.raises(CommandError):
        _dispatch(disp, device, "remoteid.scan")  # not offered
    assert log.records == []


def test_a_refusal_is_on_record(tmp_path) -> None:
    log = Log()
    disp, device, session = _ready(tmp_path, log)
    with pytest.raises(CommandError):
        _dispatch(disp, device, ATTACK, source=Source.MQTT, **ALLOWED)
    with pytest.raises(CommandError):
        _dispatch(disp, device, ATTACK)
    assert session.sent == []
    assert log.came_to() == [
        ("refused", "attack_not_accepted_over_mqtt"),
        ("refused", "terms_not_accepted"),
    ]
    assert {(entry["class"], entry["source"]) for entry in log.records} == {
        ("attack", "mqtt"),
        ("attack", "interface"),
    }


@pytest.mark.parametrize("disk", [False, None])
def test_an_attack_that_cannot_be_put_on_record_is_not_sent(tmp_path, monkeypatch, disk) -> None:
    monkeypatch.setattr(audit, "WAIT_SECONDS", 0.01)
    log = Log(disk)
    disp, device, session = _ready(tmp_path, log)
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, device, ATTACK, **ALLOWED)
    assert ei.value.code == "audit_unavailable"
    assert session.sent == []
    assert log.came_to() == [("attempt", ""), ("failed", "audit_unavailable")]
    _dispatch(disp, device, ACTIVE)  # does not wait for the disk
    assert [capability for capability, _args in session.sent] == [ACTIVE]


@pytest.mark.parametrize("capability", [ACTIVE, ATTACK])
def test_without_a_log_only_listening_is_possible(tmp_path, capability) -> None:
    disp, device, session = _ready(tmp_path, None)
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, device, capability, **ALLOWED)
    assert ei.value.code == "audit_unavailable"
    with pytest.raises(CommandError) as ei:
        _dispatch(disp, device, ATTACK)
    assert ei.value.code == "terms_not_accepted"
    _dispatch(disp, device, "ble.scan")
    assert session.sent == [("ble.scan", {})]


def test_a_stop_while_an_attack_waits_for_the_disk_wins(tmp_path) -> None:
    waiting: list[Future[bool]] = []

    class Slow(Log):
        def __call__(self, entry: dict[str, Any]) -> Future[bool]:
            waiting.append(super().__call__(entry))
            return waiting[-1]

    log = Slow(None)
    disp, device, session = _ready(tmp_path, log)

    async def scenario() -> str:
        attack = asyncio.create_task(disp.dispatch(device, ATTACK, {}, **ALLOWED))
        await asyncio.sleep(0)
        await disp.stop(device)
        waiting[0].set_result(True)
        with pytest.raises(CommandError) as ei:
            await attack
        return ei.value.code

    assert asyncio.run(scenario()) == "in_flight"
    assert (session.sent, session.stops) == ([], 1)
    assert log.came_to() == [("attempt", ""), ("failed", "in_flight")]


@pytest.mark.parametrize(
    ("broken", "code"),
    [
        (CommandError("device_not_ready"), "device_not_ready"),
        (OSError("the text stays here"), "internal"),
        (asyncio.CancelledError(), "internal"),
    ],
)
def test_one_that_fails_on_the_way_is_on_record_as_failed(tmp_path, broken, code) -> None:
    class Broken(FakeSession):
        async def send(self, capability: str, args: Mapping[str, str]) -> None:
            raise broken

    log = Log()
    disp, device, _session = _ready(tmp_path, log, Broken())
    with pytest.raises(type(broken)):
        _dispatch(disp, device, ACTIVE)
    assert log.came_to() == [("attempt", ""), ("failed", code)]


# -- how many commands a device is given -------------------------------------


def test_a_flood_does_not_reach_the_device_and_a_stop_always_does(tmp_path) -> None:
    one, other, now = _device(), _device(), [100.0]
    first, second = FakeSession(), FakeSession()
    disp = Dispatcher(_registry(tmp_path, one, other), clock=lambda: now[0])
    disp.bind(one.device_id, first, frozenset({"ble.scan"}))
    disp.bind(other.device_id, second, frozenset({"ble.scan"}))
    codes = set()
    for _ in range(500):  # fifty a second, for ten seconds
        try:
            _dispatch(disp, one.device_id, "ble.scan")
        except CommandError as err:
            codes.add(err.code)
        now[0] += 0.02
    assert codes == {"rate_limited"}
    assert AT_ONCE < len(first.sent) <= AT_ONCE + 10
    asyncio.run(disp.stop(one.device_id))
    assert first.stops == 1
    _dispatch(disp, other.device_id, "ble.scan")  # each device has its own
    assert len(second.sent) == 1
    now[0] += AT_ONCE  # left alone, it takes as many at once again
    for _ in range(AT_ONCE):
        _dispatch(disp, one.device_id, "ble.scan")
