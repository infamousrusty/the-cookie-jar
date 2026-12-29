"""Command line for the receiver.

``serve`` runs the service. Every other command is a client of the running
service's admin socket, so there is exactly one writer of the credential state.

A new token is printed once, on standard output, and nowhere else.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import http.client
import json
import logging
import socket
import sys
import time
from pathlib import Path
from typing import Any

from ..stacks import make_room
from .settings import AdminConfig, ConfigError, load
from .state import StateError

_DEFAULT_SOCKET = AdminConfig().socket
#: The file beside the socket that says why there is no receiver (addon/receiver.sh).
STOPPED = "stopped"
_TIMEOUT = 15.0
# A retention run answers when it has finished, and a backlog takes a while.
# Giving up here does not stop the run: the service carries on.
_PURGE_TIMEOUT = 900.0
# A backup begins when the upload that is being stored is done.
_BACKUP_TIMEOUT = 90.0
# A receiver that is starting writes to its index too, and hears of a backup only then.
_START_TIMEOUT = 60.0
# What the Supervisor runs before and after it copies the app's files. It gives up the
# whole backup if one of these fails, so they never do.
_HOOKS = {"backup-begin": "/v1/backup/begin", "backup-end": "/v1/backup/end"}


class AdminUnavailable(RuntimeError):
    """The admin socket could not be reached."""


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._path = path
        self._timeout = timeout

    def connect(self) -> None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(self._timeout)
            connection.connect(str(self._path))
        except OSError:
            connection.close()
            raise
        self.sock = connection


def call(
    socket_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout: float = _TIMEOUT,
) -> tuple[int, dict[str, Any]]:
    """Send one request to the admin socket and return (status, decoded body)."""
    connection = _UnixConnection(socket_path, timeout)
    try:
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        headers = {} if encoded is None else {"Content-Type": "application/json"}
        connection.request(method, path, body=encoded, headers=headers)
        response = connection.getresponse()
        raw = response.read()
    except OSError as err:
        raise AdminUnavailable(
            f"cannot reach the receiver on {socket_path}: {err.strerror or err}"
        ) from err
    finally:
        connection.close()
    try:
        decoded = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        decoded = {}
    return response.status, decoded if isinstance(decoded, dict) else {}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wardrive_receiver", description="Wardrive upload receiver."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    serve = commands.add_parser("serve", help="run the receiver")
    serve.add_argument("--config", type=Path, required=True, help="path to the TOML configuration")
    serve.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])

    def client(name: str, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument(
            "--socket", type=Path, default=_DEFAULT_SOCKET, help="admin socket of the service"
        )
        return sub

    client("status", "show what the running receiver holds")
    client("diagnostics", "print a support document: settings, versions and counts, no data")
    client("list", "list the registered nodes")
    client("purge", "delete everything past its retention period now")
    client("rebuild", "make the index anew from the archive; uploads are refused meanwhile")
    client("backup-begin", "write nothing until backup-end, so that the files can be copied")
    client("backup-end", "take uploads again")
    add = client("add", "register a node and print its token once")
    add.add_argument("name")
    add.add_argument("--quota", type=int, help="uploads per rolling hour")
    rotate = client("rotate", "replace a node's token and print the new one once")
    rotate.add_argument("source_id")
    quota = client("quota", "set a node's uploads per rolling hour")
    quota.add_argument("source_id")
    quota.add_argument("quota", type=int)
    for name, help_text in (
        ("disable", "suspend a node without revoking it"),
        ("enable", "resume a suspended node"),
        ("revoke", "remove a node; its token stops working"),
    ):
        client(name, help_text).add_argument("source_id")
    return parser


def _request(args: argparse.Namespace) -> tuple[str, str, dict[str, Any] | None]:
    command = args.command
    if command == "status":
        return "GET", "/v1/status", None
    if command == "diagnostics":
        return "GET", "/v1/diagnostics", None
    if command == "list":
        return "GET", "/v1/sources", None
    if command == "purge":
        return "POST", "/v1/retention/run", None
    if command == "rebuild":
        return "POST", "/v1/data/rebuild", {"confirm": "rebuild"}
    if command == "add":
        body: dict[str, Any] = {"name": args.name}
        if args.quota is not None:
            body["quota_per_hour"] = args.quota
        return "POST", "/v1/sources", body
    path = f"/v1/sources/{args.source_id}"
    if command == "rotate":
        return "POST", f"{path}/rotate", None
    if command == "quota":
        return "PATCH", path, {"quota_per_hour": args.quota}
    if command in {"enable", "disable"}:
        return "PATCH", path, {"enabled": command == "enable"}
    return "DELETE", path, None


def _hook(command: str, socket_path: Path) -> int:
    """Tell the running receiver of a backup. Always succeeds: see ``_HOOKS``.

    Without the socket's directory the receiver is off, and nothing is being written.
    """
    begins = command == "backup-begin"
    if not begins and not socket_path.exists():
        return 0  # It has been stopped since, or is starting, and holds nothing back.
    try:
        until = time.monotonic() + (_START_TIMEOUT if begins else 0.0)
        # One that was refused, or crashed, holds nothing back either.
        while socket_path.parent.exists() and not (socket_path.parent / STOPPED).exists():
            try:
                status, result = call(socket_path, "POST", _HOOKS[command], timeout=_BACKUP_TIMEOUT)
            except AdminUnavailable:
                if time.monotonic() >= until:
                    raise
                time.sleep(0.2)
                continue
            if status >= 400:
                print(f"warning: {result.get('error', f'HTTP {status}')}", file=sys.stderr)
            break
    except AdminUnavailable as err:
        note = ": the index in this backup may have to be made anew when it is restored"
        print(f"warning: {err}{note if begins else ''}", file=sys.stderr)
    except Exception as err:
        # Deliberately broad: a backup without this is better than none.
        print(f"warning: {err}", file=sys.stderr)
    return 0


def say_why(folder: Path | None, code: str, text: str) -> None:
    """Leave the reason why there is no receiver where the app's page finds it.

    Beside the socket: the one place that only the app's own processes can read. Whoever
    starts the receiver takes it away.
    """
    if folder is None:
        return
    with contextlib.suppress(OSError):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder / STOPPED).write_text(f"{code}\n{text}\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "serve":
        logging.basicConfig(
            level=args.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
        )
        make_room()
        # Imported here so the client commands do not need aiohttp.
        from .server import run

        # Where it is by default, for a configuration that cannot be read.
        folder = _DEFAULT_SOCKET.parent if _DEFAULT_SOCKET.parent.is_dir() else None
        try:
            config = load(args.config)
            folder = config.admin.socket.parent
            asyncio.run(run(config))
        except (ConfigError, StateError) as err:
            # A configuration or state the service refuses to run with.
            print(f"error: {err}", file=sys.stderr)
            say_why(folder, err.code, str(err))
            return 2
        except OSError as err:
            # Typically the port is taken or the data directory is not writable.
            print(f"error: cannot start: {err.strerror or err}", file=sys.stderr)
            say_why(folder, "cannot_start", err.strerror or str(err))
            return 1
        return 0

    if args.command in _HOOKS:
        return _hook(args.command, args.socket)
    method, path, body = _request(args)
    try:
        timeout = _PURGE_TIMEOUT if args.command == "purge" else _TIMEOUT
        status, result = call(args.socket, method, path, body, timeout)
    except AdminUnavailable as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if status >= 400:
        print(f"error: {result.get('error', f'HTTP {status}')}", file=sys.stderr)
        return 1
    if "token" in result:
        # The token on stdout alone, so it can be captured; the warning on stderr.
        print(f"source_id: {result['source_id']}", file=sys.stderr)
        print("This token is shown once and is not stored. Copy it now.", file=sys.stderr)
        print(result["token"])
    else:
        print(json.dumps(result, indent=2, sort_keys=True))
    return 0
