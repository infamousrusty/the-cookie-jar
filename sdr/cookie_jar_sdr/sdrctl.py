"""``sdrctl``: what is done on the machine itself, without the console.

::

    sdrctl status                    whether the controller answers
    sdrctl administrator NAME        add an administrator, or set a new password
    sdrctl backup [--keep N | FILE]  write a backup now
    sdrctl restore FILE              put a backup in place; stop the controller first
    sdrctl join                      on another machine: join a platform
    sdrctl invitation                on another machine: which server that would be
    sdrctl probe                     beside the agent: try out a radio, step by step

A "-" in the place of FILE is the standard output of "backup" and the standard input of
"restore". So a backup goes from a container to wherever it shall lie, and back.

The password and the text to join are asked for. From a program, give them on
standard input.

It ends with 0 if all went well, and with 1 if a setting or a file is wrong or if
something was refused. "join" ends with 75 where the platform was not there, or had no time:
then the same text may still work in a moment.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import re
import shutil
import sys
import tempfile
import termios
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

import msgspec

from . import __version__
from .contracts import ERROR_CODES, ContractError, Delivery, as_data
from .interface import Joined, JoinRequest, User
from .link import Call, CallClient, NewAdministrator
from .link.calls import BackupFile, BackupWish, Status, result_of
from .link.joining import NodeKey, from_text
from .link.ways import Remote, Unreachable, WrongServer
from .runtime import ConfigError, Paths, machine_name
from .store import StoreError
from .store.database import GIVEN, restore, settle

#: Refusals that end by themselves.
_LATER: Final = frozenset({"unavailable", "too_many_requests"})
#: In the place of a file: standard input or output.
_STREAM: Final = Path("-")


def _password() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("New password (15 characters or more): ")
    if getpass.getpass("The same again: ") != first:
        raise ContractError("bad_record", "the two are not the same")
    return first


def _pasted() -> str:
    """One line from standard input.

    A terminal by itself hands over 4095 characters of a line and drops the rest, and
    it shows them. This one can be longer, and holds a secret.
    """
    if not sys.stdin.isatty():
        return sys.stdin.readline()
    print("Paste the text from the console, then press Enter. It is not shown:", flush=True)
    end = sys.stdin.fileno()
    before = termios.tcgetattr(end)
    mode = termios.tcgetattr(end)
    mode[3] &= ~(termios.ICANON | termios.ECHO)
    mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0
    text = b""
    termios.tcsetattr(end, termios.TCSADRAIN, mode)
    try:
        while not text.endswith((b"\n", b"\x04")) and (more := os.read(end, 4096)):
            text += more
    finally:
        termios.tcsetattr(end, termios.TCSADRAIN, before)
    return text.decode("utf-8", "replace")


async def _ask(
    paths: Paths, operation: str, answer: type[msgspec.Struct], body: msgspec.Struct | None = None
) -> Any:
    async with CallClient(paths.local_socket) as client:
        content = None if body is None else as_data(body)
        return result_of(await client.call(Call(operation=operation, body=content)), answer)


def _status(paths: Paths, _: argparse.Namespace) -> None:
    now: Status = asyncio.run(_ask(paths, "local.status", Status))
    print(f"controller {now.version}, database version {now.schema_version}")
    print(f"{now.accounts} account(s), {now.administrators} administrator(s)")


def _administrator(paths: Paths, arguments: argparse.Namespace) -> None:
    body = NewAdministrator(name=arguments.name, password=_password())
    user: User = asyncio.run(_ask(paths, "local.administrator", User, body))
    print(f"{user.name} is an administrator and can sign in with the new password")


def _backup(paths: Paths, arguments: argparse.Namespace) -> None:
    wish = BackupWish(keep=arguments.keep)
    if arguments.file is not None and arguments.keep:
        raise ConfigError("--keep is for the backups in the platform's own folder, without a file")
    if arguments.file == _STREAM and sys.stdout.isatty():
        raise ConfigError("a backup is no text for a screen; send it to a file")
    made: BackupFile = asyncio.run(_ask(paths, "local.backup", BackupFile, wish))
    if arguments.file is None:
        print(made.path)
        return
    # The copy lies elsewhere afterwards, or nowhere. If ours stayed when it does not get
    # there, a place that is full would fill up our disk as well, one backup every night.
    try:
        if arguments.file == _STREAM:
            with open(made.path, "rb") as backup:
                shutil.copyfileobj(backup, sys.stdout.buffer)
            sys.stdout.buffer.flush()
        else:
            _copy(Path(made.path), arguments.file)
    finally:
        Path(made.path).unlink()


def _copy(ours: Path, there: Path) -> None:
    number = os.open(there, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_CLOEXEC, 0o600)
    try:
        with open(ours, "rb") as backup, open(number, "wb") as target:
            shutil.copyfileobj(backup, target)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        there.unlink()
        raise


def _given(paths: Paths, file: Path) -> Path | None:
    """What came at the standard input, in a file that SQLite can open."""
    if file != _STREAM:
        return None
    if sys.stdin.isatty():
        raise ConfigError("send a backup to the standard input")
    # Not in /tmp, which is small in a container.
    number, name = tempfile.mkstemp(prefix=GIVEN, suffix=".db", dir=paths.state)
    given = Path(name)
    try:
        with open(number, "wb") as target:
            shutil.copyfileobj(sys.stdin.buffer, target)
    except BaseException:
        given.unlink()
        raise
    return given


def _restore(paths: Paths, arguments: argparse.Namespace) -> None:
    given = _given(paths, arguments.file)
    try:
        replaced = restore(paths.state, given or arguments.file)
    finally:
        if given is not None:
            given.unlink(missing_ok=True)
    print("restored; everybody has to sign in again, and programs need new tokens")
    print("other machines wait until an administrator lets them in again")
    print("accounts, passwords and roles are as they were when the backup was made")
    print("the notice about listening has to be accepted again; look at the band plan in use")
    if replaced is not None:
        print(f"the database that was there before: {replaced}")


def _settle(paths: Paths, arguments: argparse.Namespace) -> None:
    if not re.fullmatch(r"[0-9a-f]{32}", arguments.mark):
        raise ConfigError("a mark is 32 digits from 0 to 9 and a to f")
    replaced = settle(paths.state, arguments.mark, arguments.copy)
    if replaced is not None:
        print(f"the database was damaged and lies at {replaced}; the copy has taken its place")


def _invitation(_: Paths, __: argparse.Namespace) -> None:
    address = urlsplit(from_text(_pasted()).url)
    print(address.hostname, address.port or 443)


def _join(paths: Paths, arguments: argparse.Namespace) -> None:
    file: Path = arguments.file or paths.state / "node.json"
    if file.exists():
        raise ConfigError(
            f"{file} is there: this machine has joined already. To join again, move it away"
        )
    if not os.access(file.parent, os.W_OK):
        # The code works once, so this must not be found out afterwards.
        raise ConfigError(f"no file can be written in {file.parent}")
    invitation = from_text(_pasted())

    async def join() -> Joined:
        async with Remote(
            invitation.url, invitation.authority, pinned=invitation.pinned
        ) as platform:
            return await platform.join(
                JoinRequest(code=invitation.code, software=__version__, machine=machine_name())
            )

    joined = asyncio.run(join())
    NodeKey(
        url=invitation.url,
        authority=invitation.authority,
        pinned=invitation.pinned,
        node_id=joined.node_id,
        key=joined.key,
    ).save(file)
    print(f"joined as {joined.node_id}; the key is in {file}")
    print("An administrator has to let this machine in, in the console under Machines.")


def _probe(_: Paths, arguments: argparse.Namespace) -> None:
    # Only where the drivers are.
    from .agent.probe import Wishes, probe

    wishes = Wishes(
        driver=arguments.driver,
        place=arguments.place,
        minutes=arguments.minutes,
        centre_hz=arguments.frequency,
        sample_rate_sps=arguments.rate,
        delivery=arguments.delivery,
        spectrum_size=arguments.size,
        unplug=not arguments.keep_plugged_in,
    )
    if not probe(os.environ, wishes):
        raise ConfigError("not everything works; the lines above say what")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sdrctl", description="Look after the SDR platform.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="whether the controller answers").set_defaults(do=_status)
    administrator = commands.add_parser(
        "administrator", help="add an administrator, or set a new password for one"
    )
    administrator.add_argument("name")
    administrator.set_defaults(do=_administrator)
    backup = commands.add_parser("backup", help="write a backup now")
    backup.add_argument(
        "--keep",
        type=int,
        default=0,
        metavar="N",
        help="without FILE: delete the backups that were written like this but the newest N",
    )
    backup.add_argument(
        "file", type=Path, nargs="?", help="where it shall lie, or - for the standard output"
    )
    backup.set_defaults(do=_backup)
    back = commands.add_parser("restore", help="put a backup in place; stop the controller first")
    back.add_argument("file", type=Path, help="the backup, or - for the standard input")
    back.set_defaults(do=_restore)
    calm = commands.add_parser(
        "settle",
        help="before each start where something else makes the backups: notice that one was "
        "put back, and trust nobody then until an administrator has looked",
    )
    calm.add_argument("--mark", required=True, help="another one in each copy of the data")
    calm.add_argument(
        "--copy", type=Path, help="what takes the place of a missing or damaged database"
    )
    calm.set_defaults(do=_settle)
    join = commands.add_parser("join", help="on another machine: join a platform")
    join.add_argument("--file", type=Path, help="where to keep the key of this machine")
    join.set_defaults(do=_join)
    commands.add_parser(
        "invitation", help="which server and port a text to join is for; asks nobody"
    ).set_defaults(do=_invitation)
    probe = commands.add_parser(
        "probe", help="beside the agent: try out a radio that nothing else uses, step by step"
    )
    probe.add_argument("--driver", default="", help="one of SDR_DRIVERS; by default the first")
    probe.add_argument("--place", default="", help="which radio, if there is more than one")
    probe.add_argument("--minutes", type=float, default=10, help="how long to listen (10)")
    probe.add_argument("--frequency", type=int, help="in Hz; by default what fits the driver")
    probe.add_argument("--rate", type=int, help="samples/s; by default what fits the driver")
    probe.add_argument(
        "--delivery",
        type=Delivery,
        choices=list(Delivery),
        help="what the radio delivers, if it has a choice",
    )
    probe.add_argument("--size", type=int, help="points of a spectrum that the radio works out")
    probe.add_argument(
        "--keep-plugged-in", action="store_true", help="leave out what needs your hands"
    )
    probe.set_defaults(do=_probe)
    return parser


def main(argv: list[str] | None = None, environment: Mapping[str, str] = os.environ) -> int:
    arguments = _parser().parse_args(argv)
    try:
        arguments.do(Paths.read(environment), arguments)
    except ContractError as exc:
        detail = "" if str(exc) == exc.code else f" ({exc})"
        print(f"sdrctl: {ERROR_CODES[exc.code]}{detail}", file=sys.stderr)
        later = arguments.command == "join" and exc.code in _LATER
        return os.EX_TEMPFAIL if later else 1
    except Unreachable as exc:
        print(f"sdrctl: the platform cannot be reached: {exc}", file=sys.stderr)
        return 1 if isinstance(exc, WrongServer) else os.EX_TEMPFAIL
    except (ConfigError, StoreError, OSError) as exc:
        print(f"sdrctl: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
