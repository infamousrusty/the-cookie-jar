"""One capture at a time (``capture/service.py``), with a scripted source."""

from __future__ import annotations

import asyncio

import pytest

from biscuit_bridge.capture import CaptureError, CaptureService, RawLine
from biscuit_bridge.capture import service as service_module

NAMED = "DATA:AP:Smith home,AA:BB:CC:11:22:33,6,-50,OPEN"
UNKNOWN = "HELLO Smith"


class Source:
    """Gives its lines, then waits to be stopped unless it ``ends`` by itself."""

    def __init__(self, *texts: str, ends: str = "", start_error=None, stop_error=None) -> None:
        self.texts = texts
        self.ended = ends
        self.start_error = start_error
        self.stop_error = stop_error
        self.started: tuple[int, int] | None = None
        self.closed = 0
        self.stopped = asyncio.Event()
        self.fail: Exception | None = None
        self.close_error: Exception | None = None

    async def start(self, seconds: int, lines: int) -> None:
        await asyncio.sleep(0)
        if self.start_error is not None:
            raise self.start_error
        self.started = (seconds, lines)

    async def lines(self):
        for ms, text in enumerate(self.texts):
            yield RawLine(ms, "tx" if text.startswith("CMD:") else "rx", text)
        if self.fail is not None:
            raise self.fail
        if not self.ended:
            await self.stopped.wait()
            self.ended = "stopped"

    async def stop(self, *, now: bool = False) -> None:
        self.at_once = now
        if self.stop_error is not None:
            raise self.stop_error
        self.stopped.set()

    async def close(self) -> None:
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


async def settle(service: CaptureService) -> None:
    async with asyncio.timeout(5):
        while service.status()["state"] in ("starting", "running"):
            await asyncio.sleep(0)


def refused(call, *args) -> str:
    with pytest.raises(CaptureError) as err:
        call(*args)
    return err.value.code


def test_a_capture_is_stopped_reviewed_and_the_chosen_lines_downloaded():
    async def scenario():
        clock = Clock()
        service = CaptureService(clock=clock)
        assert service.status()["state"] == "idle"
        source = Source("CMD:scanap:", NAMED, UNKNOWN)
        await service.start(source, seconds=30)
        await asyncio.sleep(0.01)
        clock.now += 10
        status = service.status()
        assert (status["state"], status["lines"], status["flagged"]) == ("running", 3, 1)
        assert (status["seconds_left"], status["expires_in"]) == (20, None)
        assert status["ending"] is False
        clock.now += 20
        assert service.status()["ending"] is True  # its last lines are awaited
        assert refused(service.review) == "not_ready"

        await service.stop()
        assert source.closed == 1  # the source dropped its raw lines
        assert source.at_once is False
        status = service.status()
        assert (status["state"], status["ended"]) == ("ready", "stopped")
        assert (status["seconds_left"], status["expires_in"]) == (None, 900)

        lines = service.review()
        assert [(item.ms, item.direction, item.line.flagged) for item in lines] == [
            (0, "tx", False),
            (1, "rx", False),
            (2, "rx", True),
        ]
        assert "Smith" not in repr(lines)

        text = service.download({1, 0}).decode()
        assert text.splitlines()[1:4] == [
            "# 2 of 3 lines",
            "# ms\tdirection\tline",
            "0\ttx\tCMD:scanap:",
        ]
        assert text.endswith(f"1\trx\t{lines[1].line.text}\n")
        assert refused(service.download, set()) == "nothing_selected"
        assert refused(service.download, {3}) == "bad_selection"
        assert refused(service.download, {-1}) == "bad_selection"

        service.clear()
        assert service.status()["state"] == "idle"
        assert refused(service.review) == "not_ready"

    asyncio.run(scenario())


def test_the_app_ending_does_not_wait_for_the_last_lines():
    async def scenario():
        service, source = CaptureService(), Source(NAMED)
        await service.start(source, seconds=30)
        await asyncio.sleep(0.01)
        await service.aclose()
        assert (source.at_once, source.closed) == (True, 1)

    asyncio.run(scenario())


def test_a_source_that_ends_by_itself_says_why():
    async def scenario():
        service = CaptureService()
        await service.start(Source(NAMED, ends="time_limit"), seconds=1)
        await settle(service)
        assert service.status()["ended"] == "time_limit"

    asyncio.run(scenario())


def test_only_one_capture_runs_at_a_time():
    async def scenario():
        service = CaptureService()
        first = asyncio.create_task(service.start(Source(), seconds=5))
        await asyncio.sleep(0)
        assert service.status()["state"] == "starting"
        for _ in range(2):  # while it starts, and once it runs
            with pytest.raises(CaptureError, match="already_running"):
                await service.start(Source(), seconds=5)
            assert refused(service.clear) == "already_running"
            await first
        await service.aclose()
        assert service.status()["state"] == "idle"

    asyncio.run(scenario())


def test_a_source_that_cannot_start_leaves_nothing_behind():
    async def scenario():
        service = CaptureService()
        with pytest.raises(OSError):
            await service.start(Source(start_error=OSError()), seconds=5)
        assert service.status()["state"] == "idle"
        await service.start(Source(ends="stopped"), seconds=5)
        await settle(service)

    asyncio.run(scenario())


def test_a_request_is_cut_down_to_the_limits():
    async def scenario():
        service = CaptureService()
        for asked, given in ((10**6, 120), (-1, 1)):
            source = Source(ends="stopped")
            await service.start(source, seconds=asked, lines=asked)
            await settle(service)
            assert source.started == (given, 5000 if asked > 0 else 1)

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", ["lines", "bytes"])
def test_a_source_that_ignores_the_limits_is_cut_off(limit, monkeypatch):
    if limit == "bytes":
        monkeypatch.setattr(service_module, "MAX_BYTES", 2 * len(NAMED))

    async def scenario():
        service = CaptureService()
        source = Source(NAMED, NAMED, NAMED)
        await service.start(source, seconds=5, lines=2 if limit == "lines" else 100)
        await settle(service)
        status = service.status()
        assert (status["lines"], status["ended"], source.closed) == (2, "cap_reached", 1)
        header = service.download({0}).decode().splitlines()[1]
        assert header == "# 1 of 2 lines, cut short at the size limit"

    asyncio.run(scenario())


def test_what_was_captured_before_a_failure_is_kept_and_its_text_not_logged(caplog):
    async def scenario():
        service = CaptureService()
        source = Source(NAMED)
        source.fail = OSError("Smith")
        source.close_error = OSError("Smith")
        await service.start(source, seconds=5)
        await settle(service)
        status = service.status()
        assert (status["lines"], status["ended"]) == (1, "interrupted")
        assert status["released"] is False  # the page says what may still be running
        service.clear()
        assert service.status()["released"] is True

    asyncio.run(scenario())
    assert "capture ended early: OSError" in caplog.text
    assert "Smith" not in caplog.text


def test_a_source_that_never_ends_is_abandoned():
    async def scenario():
        service = CaptureService(grace_seconds=-0.95)
        await service.start(Source(NAMED), seconds=1)
        await settle(service)
        assert service.status()["ended"] == "interrupted"

    asyncio.run(scenario())


@pytest.mark.parametrize("wait", [0, 0.01])
def test_a_source_that_cannot_be_stopped_is_dropped(wait):
    # With no wait the capture has not taken its first step yet.
    async def scenario():
        service = CaptureService()
        source = Source(NAMED, stop_error=OSError())
        await service.start(source, seconds=5)
        if wait:
            await asyncio.sleep(wait)
        await service.stop()
        status = service.status()
        assert (status["state"], status["ended"], source.closed) == ("ready", "interrupted", 1)
        assert status["released"] is True
        await service.stop()  # nothing left to stop

    asyncio.run(scenario())


def test_a_source_that_ignores_being_stopped_is_dropped():
    async def scenario():
        service = CaptureService(grace_seconds=0.01)
        source = Source(NAMED)
        source.stop = lambda: asyncio.sleep(0)
        await service.start(source, seconds=5)
        await asyncio.sleep(0)
        await service.stop()
        assert (service.status()["state"], source.closed) == ("ready", 1)

    asyncio.run(scenario())


def test_a_finished_capture_is_forgotten():
    async def scenario():
        clock = Clock()
        service = CaptureService(retention_seconds=60, clock=clock)
        await service.start(Source(NAMED, ends="stopped"), seconds=5)
        await settle(service)
        clock.now += 59
        assert len(service.review()) == 1
        clock.now += 1
        assert refused(service.review) == "not_ready"
        assert service.status()["lines"] == 0

    asyncio.run(scenario())
