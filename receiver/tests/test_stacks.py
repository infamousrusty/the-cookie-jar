"""A file that is nested too deep is refused, in a thread as well."""

from __future__ import annotations

import subprocess
import sys

PROGRAM = """
import json, threading
from wardrive_receiver.service import cli
from wardrive_receiver.service import server

def read():
    try:
        json.loads("[" * 200_000)
    except RecursionError:
        print("refused")

async def run(config):
    thread = threading.Thread(target=read)
    thread.start()
    thread.join()

server.run = run
cli.load = lambda path: type("C", (), {"admin": cli.AdminConfig()})()
raise SystemExit(cli.main(["serve", "--config", "none"]))
"""


def test_the_service_makes_room_before_it_starts_a_thread():
    # In a process of its own, because the fault that this is about would end the process.
    done = subprocess.run(
        [sys.executable, "-c", PROGRAM],
        env={"PYTHONPATH": ":".join(sys.path)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stdout) == (0, "refused\n"), done.stderr
