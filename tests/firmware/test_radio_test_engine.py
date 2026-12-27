"""Build and run the C++ tests of the development image's test engine.

The engine decides what a test board may send. It is plain C++ without ESPHome,
so it runs here on a simulated radio, with the address and undefined behaviour
sanitizers on. What it does on a chip is checked by hand (docs/development-image.md).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
COMPONENT = ROOT / "esphome" / "components" / "radio_test"
TESTS = ROOT / "tests" / "firmware" / "radio_test" / "test_engine.cpp"


def _compiler() -> str:
    compiler = os.environ.get("CXX") or shutil.which("g++") or shutil.which("clang++")
    if compiler is None:
        if os.environ.get("CI"):
            pytest.fail("no C++ compiler: the board's limits would go untested")
        pytest.skip("no C++ compiler")
    return compiler


def test_engine(tmp_path: Path) -> None:
    program = tmp_path / "test_engine"
    build = subprocess.run(
        [
            _compiler(),
            "-std=c++20",
            "-O1",
            "-g",
            "-Wall",
            "-Wextra",
            "-Wshadow",
            "-Werror",
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-I",
            str(COMPONENT),
            str(COMPONENT / "engine.cpp"),
            str(TESTS),
            "-o",
            str(program),
        ],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(program)], capture_output=True, text=True, timeout=180, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
