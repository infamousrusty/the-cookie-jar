"""Bruce is recognised and offered nothing (``adapters/bruce.py``)."""

from __future__ import annotations

import pytest

from biscuit_bridge.adapters import BruceAdapter
from biscuit_bridge.platform import ids
from biscuit_bridge.platform.adapter import DecodeContext, FirmwareInfo
from biscuit_bridge.platform.errors import CommandError

ANSWER = ["Bruce v1.17", "0a1b2c3", "SDK: v5.5.1", "MAC addr: 02:00:00:00:00:01", "Device: X"]


def test_it_is_known_by_its_answer_and_its_address_is_not_kept() -> None:
    info = BruceAdapter().parse_identity(ANSWER)
    assert info is not None and (info.adapter, info.version) == ("bruce", "1.17")
    assert "02:00" not in repr(info)


@pytest.mark.parametrize("left_out", ["Bruce", "SDK", "Device"])
def test_part_of_the_answer_is_not_enough(left_out) -> None:
    lines = [line for line in ANSWER if not line.startswith(left_out)]
    assert BruceAdapter().parse_identity(lines) is None


def test_it_offers_nothing_and_reads_nothing() -> None:
    adapter = BruceAdapter()
    assert adapter.declared_capabilities(FirmwareInfo("bruce", "Bruce")) == frozenset()
    assert adapter.probe_request() is None
    ctx = DecodeContext(
        device_id=ids.new_device_id(),
        transport="serial",
        rx_ts="2026-12-27T00:00:00.000Z",
        adapter="bruce",
    )
    assert not adapter.decode("Bruce v1.17", ctx)
    with pytest.raises(CommandError) as refused:
        adapter.encode("wifi.scan.ap", {})
    assert refused.value.code == "not_offered"
