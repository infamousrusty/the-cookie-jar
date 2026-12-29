"""One machine for all tests of the image, started from nothing."""

from __future__ import annotations

import base64
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import vm


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--image", type=Path, required=True, help="the image, as it was built")


@pytest.fixture(scope="session")
def network(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The folder with the leases. There is room for one machine at a time."""
    folder = tmp_path_factory.mktemp("network")
    process = vm.make_network(folder)
    yield folder
    process.kill()


@pytest.fixture(scope="session")
def machine(
    request: pytest.FixtureRequest, network: Path, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[vm.Machine]:
    folder = tmp_path_factory.mktemp("machine")
    machine = vm.Machine(request.config.getoption("--image").resolve(), folder)
    machine.set_up()
    machine.start()
    try:
        machine.wait_for_ssh()
        yield machine
    finally:
        try:
            if kept := os.environ.get("KEEP_LOGS"):
                keep(machine, Path(kept))
        finally:
            machine.cut_power()


def keep(machine: vm.Machine, target: Path) -> None:
    """What explains a failure: the serial line, the journal and the last screen."""
    target.mkdir(parents=True, exist_ok=True)
    for name in ("serial.log", "qemu.log", "events.log"):
        if (machine.folder / name).exists():
            shutil.copy(machine.folder / name, target)
    screen = b""
    if machine.process and machine.process.poll() is None:
        screen = machine.screen("last").read_bytes()
        (target / "last.png").write_bytes(screen)
    journal = machine.journal()
    (target / "journal.txt").write_text(journal)
    if machine.process is None:
        # Nobody got in. Then the reason stands at the end, and is wanted in the log as well,
        # which everybody can read who can see the run.
        if (told := machine.folder / "events.log").exists():
            print(told.read_text()[-3000:], file=sys.stderr)
        print((machine.folder / "serial.log").read_text(errors="replace")[-3000:], file=sys.stderr)
        print(f"the last screen, a PNG: {base64.b64encode(screen).decode()}", file=sys.stderr)
        print(machine.on_disk(), file=sys.stderr)
        print("\n".join(journal.splitlines()[-150:]), file=sys.stderr)
