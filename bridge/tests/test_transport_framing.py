"""The bridge's transports use the shared bounded framing, and the runner
rate limits the reply a device can solicit.

``ble_transport``, ``uart_reader`` and ``runner`` talk to hardware, so they are
outside the coverage gate; these tests cover the part that handles untrusted
input, with the radio and the serial port replaced.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from biscuit_bridge import runner as runner_module
from biscuit_bridge import uart_reader
from biscuit_bridge.ble_transport import BiscuitBleClient
from biscuit_bridge.config import BridgeConfig, SerialConfig
from biscuit_bridge.runner import Runner
from biscuit_bridge.stream import MAX_LINE_BYTES, TIME_SYNC_MIN_INTERVAL

BT_LINE = b"DATA:BT:Tag,11:22:33:44:55:66,-60,BLE\n"

# -- BLE notifications --------------------------------------------------------


def test_ble_notifications_are_reassembled_into_lines():
    lines: list[str] = []
    client = BiscuitBleClient("AA:BB:CC:DD:EE:FF", on_line=lines.append)
    client._handle_notify(None, bytearray(BT_LINE[:20]))
    assert lines == []
    client._handle_notify(None, bytearray(BT_LINE[20:] + b"STATUS:1:Ready\n"))
    assert lines == ["DATA:BT:Tag,11:22:33:44:55:66,-60,BLE", "STATUS:1:Ready"]


def test_ble_newline_free_flood_is_bounded_and_never_reaches_the_handler():
    lines: list[str] = []
    client = BiscuitBleClient("AA:BB:CC:DD:EE:FF", on_line=lines.append)
    for _ in range(500):
        client._handle_notify(None, bytearray(b"A" * 240))
    assert client._lines.pending <= MAX_LINE_BYTES
    client._handle_notify(None, bytearray(b"\nSTATUS:1:Ready\n"))
    assert lines == ["STATUS:1:Ready"]
    assert client._lines.dropped_lines == 1


def test_ble_handler_fault_does_not_lose_the_rest_of_the_notification(caplog):
    seen: list[str] = []

    def handler(line: str) -> None:
        if line.startswith("ERROR"):
            raise RuntimeError("handler fault")
        seen.append(line)

    client = BiscuitBleClient("AA:BB:CC:DD:EE:FF", on_line=handler)
    with caplog.at_level(logging.ERROR, logger="biscuit_bridge.ble"):
        client._handle_notify(None, bytearray(b"ERROR:x\nSTATUS:1:Ready\n"))
    assert seen == ["STATUS:1:Ready"]
    assert any("line handler raised" in r.message for r in caplog.records)


# -- UART ---------------------------------------------------------------------


class FakePort:
    """A serial port that yields scripted chunks, then stops the reader."""

    def __init__(self, reader_ref: list, script: list) -> None:
        self._reader_ref = reader_ref
        self._script = script
        self.closed = False

    def read(self, _size: int) -> bytes:
        if not self._script:
            self._reader_ref[0].stop()
            return b""
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self) -> None:
        self.closed = True


def read_uart(monkeypatch, script: list) -> tuple[list[str], uart_reader.UartReader]:
    reader_ref: list = []
    monkeypatch.setattr(
        uart_reader.serial, "Serial", lambda *_a, **_k: FakePort(reader_ref, script)
    )
    reader = uart_reader.UartReader(SerialConfig())
    reader_ref.append(reader)
    lines: list[str] = []
    reader.read_lines(lines.append)
    return lines, reader


def test_uart_chunks_are_reassembled_into_lines(monkeypatch):
    lines, _ = read_uart(monkeypatch, [BT_LINE[:9], BT_LINE[9:] + b"STATUS:1:", b"Ready\r\n"])
    assert lines == ["DATA:BT:Tag,11:22:33:44:55:66,-60,BLE", "STATUS:1:Ready"]


def test_uart_oversized_line_is_dropped_whole(monkeypatch):
    # The old bound kept the last 512 bytes of the buffer, so the end of an
    # oversized line was parsed as if a record began there.
    forged = b"DATA:BT:Forged,11:22:33:44:55:66,-40,BLE"
    script = [b"X" * 256] * 40 + [forged + b"\n", b"STATUS:1:Ready\n"]
    lines, reader = read_uart(monkeypatch, script)
    assert lines == ["STATUS:1:Ready"]
    assert reader._lines.dropped_lines == 1


def test_uart_partial_line_is_dropped_when_the_port_is_reopened(monkeypatch):
    script = [b"ERROR:before the unpl", OSError("device gone"), b"STATUS:1:Ready\n"]
    lines, _ = read_uart(monkeypatch, script)
    assert lines == ["STATUS:1:Ready"]


def test_uart_handler_fault_does_not_stop_the_reader(monkeypatch, caplog):
    reader_ref: list = []
    script = [b"ERROR:x\nSTATUS:1:Ready\n"]
    monkeypatch.setattr(
        uart_reader.serial, "Serial", lambda *_a, **_k: FakePort(reader_ref, script)
    )
    reader = uart_reader.UartReader(SerialConfig())
    reader_ref.append(reader)
    seen: list[str] = []

    def handler(line: str) -> None:
        if line.startswith("ERROR"):
            raise RuntimeError("handler fault")
        seen.append(line)

    with caplog.at_level(logging.ERROR, logger="biscuit_bridge.uart"):
        reader.read_lines(handler)
    assert seen == ["STATUS:1:Ready"]


# -- time requests ------------------------------------------------------------


class StubPublisher:
    def __getattr__(self, name):
        return lambda *_a, **_k: None


class FakeBle:
    def __init__(self, error: Exception | None = None) -> None:
        self.syncs = 0
        self._error = error

    async def send_time_sync(self) -> None:
        self.syncs += 1
        if self._error is not None:
            raise self._error


class FakeTime:
    def __init__(self) -> None:
        self.now = 500.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def fake_time(monkeypatch):
    fake = FakeTime()
    monkeypatch.setattr(runner_module, "time", fake)
    return fake


def test_runner_answers_repeated_time_requests_once_per_interval(fake_time):
    async def main() -> FakeBle:
        runner = Runner(BridgeConfig(), StubPublisher())
        runner._loop = asyncio.get_running_loop()
        runner._ble = ble = FakeBle()
        for _ in range(200):
            runner._on_line("TIME:REQUEST:")
        await asyncio.sleep(0.05)
        assert ble.syncs == 1

        fake_time.now += TIME_SYNC_MIN_INTERVAL - 0.001
        runner._on_line("TIME:REQUEST:")
        await asyncio.sleep(0.05)
        assert ble.syncs == 1

        fake_time.now += 0.001
        runner._on_line("TIME:REQUEST:")
        await asyncio.sleep(0.05)
        return ble

    assert asyncio.run(main()).syncs == 2


def test_runner_ignores_a_time_request_with_no_link(fake_time):
    async def main() -> None:
        runner = Runner(BridgeConfig(), StubPublisher())
        runner._on_line("TIME:REQUEST:")  # no loop, no BLE client: nothing to do
        runner._loop = asyncio.get_running_loop()
        runner._on_line("TIME:REQUEST:")
        # The gate was not spent on requests that could not be answered.
        runner._ble = ble = FakeBle()
        runner._on_line("TIME:REQUEST:")
        await asyncio.sleep(0.05)
        assert ble.syncs == 1

    asyncio.run(main())


def test_runner_logs_a_failed_time_reply_and_carries_on(fake_time, caplog):
    async def main() -> None:
        runner = Runner(BridgeConfig(), StubPublisher())
        runner._loop = asyncio.get_running_loop()
        runner._ble = FakeBle(error=RuntimeError("not connected"))
        runner._on_line("TIME:REQUEST:")
        await asyncio.sleep(0.05)
        runner._on_line("STATUS:1:Ready")  # the line handler still works

    with caplog.at_level(logging.DEBUG, logger="biscuit_bridge.runner"):
        asyncio.run(main())
    assert any("time sync reply failed" in r.message for r in caplog.records)
