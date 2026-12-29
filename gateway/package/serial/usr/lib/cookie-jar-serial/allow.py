#!/usr/bin/python3 -I
"""Say at the gateway which serial devices may be sent more than the scan commands.

Without this, The Cookie Jar can send a device only what is on the gateway's own list:
questions, scans that receive, and what ends them. The app cannot change that, whoever
has taken it over. Only somebody who is signed in here can.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))

from boards import (
    LONGEST_UNLOCK_S,
    OWED,
    TRUSTED,
    UNLOCKED,
    Board,
    now,
    offered,
    unlocked_for,
)

#: The guard looks once a second, and a device may take its time.
STOPPED_WITHIN_S: Final = 15.0


def shown(board: Board) -> str:
    left = unlocked_for(board.id)
    if left == float("inf"):
        return "anything, for good"
    return f"anything, for {left / 60:.0f} more min" if left else "the scan commands"


def table(boards: list[Board]) -> str:
    if not boards:
        return "No serial device is in use. See: sudo cookie-jar-usb list"
    rows = [("DEVICE", "ID", "NAME", "MAY BE SENT")]
    rows += [(b.tty, b.id, b.name or f"{b.vendor}:{b.product}", shown(b)) for b in boards]
    wide = [max(len(row[at]) for row in rows) for at in range(4)]
    return "\n".join(
        "  ".join(text.ljust(wide[at]) for at, text in enumerate(row)).rstrip() for row in rows
    )


def write(folder: Path, name: str, text: str) -> None:
    temporary = folder / ".new"
    temporary.write_text(text, encoding="ascii")
    temporary.chmod(0o644)  # the guard has to read it, whatever the umask here is
    os.replace(temporary, folder / name)


def take_back(board: str) -> bool:
    """Take back what was allowed. Whether nothing that it started can still run."""
    for folder in (UNLOCKED, TRUSTED):
        (folder / board).unlink(missing_ok=True)
    until = time.monotonic() + STOPPED_WITHIN_S
    while (OWED / board).exists():
        if time.monotonic() > until:
            return False
        time.sleep(0.1)
    return True


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cookie-jar-serial", description=__doc__.split("\n\n")[0])
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="show the serial devices")
    unlock = actions.add_parser("unlock", help="let the app send a device anything, for a while")
    unlock.add_argument("--minutes", type=int, default=15, help="1 to 60, 15 if not given")
    trust = actions.add_parser(
        "trust", help="the same for good: only for a LoRa radio, never for a board with attacks"
    )
    lock = actions.add_parser("lock", help="take both back, and end what is running")
    for action in (unlock, trust, lock):
        action.add_argument("device", help="such as ttyUSB0, or its id")
    asked = parser.parse_args(arguments)
    if os.geteuid() != 0:
        print("This needs sudo.", file=sys.stderr)
        return 2

    boards = list(offered().values())
    if asked.action != "list":
        chosen = [board for board in boards if asked.device in (board.tty, board.id)]
        if not chosen:
            print("Refused: there is no such device.", file=sys.stderr)
            return 1
        if asked.action == "unlock":
            if not 1 <= asked.minutes <= LONGEST_UNLOCK_S // 60:
                print("Refused: 1 to 60 minutes.", file=sys.stderr)
                return 1
            write(UNLOCKED, chosen[0].id, f"{int(now()) + asked.minutes * 60}")
        elif asked.action == "trust":
            if not chosen[0].has_serial:
                print(
                    "Refused: it has no serial number, so this would trust whatever is"
                    " plugged into the same socket later.",
                    file=sys.stderr,
                )
                return 1
            write(TRUSTED, chosen[0].id, "")
        elif not take_back(chosen[0].id):
            print(
                "Locked, but the device takes nothing, so it could not be told to stop."
                " The gateway goes on trying. Pull it out to be sure.",
                file=sys.stderr,
            )
            return 1
    print(table(boards))
    return 0


if __name__ == "__main__":
    sys.exit(main())
