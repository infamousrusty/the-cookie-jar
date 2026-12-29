#!/usr/bin/env python3
"""Send device lines to The Cookie Jar while they are being heard.

Reads one JSON object a line from the standard input, as ``docs/ingest/device-lines.md``
describes them, and hands them to the receiver over a live link. Needs Python 3.9 or later
and nothing else, so it can be copied to the machine that listens:

    my-scanner | COOKIE_JAR_TOKEN=... python3 cookie_jar_send.py \\
        https://192.0.2.10:8443 --certificate cookie-jar-receiver.pem

What the receiver has not confirmed is kept in memory and sent again after a lost link. When
the input ends, the rest is sent first. The exit code is 0 if everything was confirmed, 1 if
something was not, and 2 if the receiver will not have this sender at all.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import socket
import ssl
import struct
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

PATH = "/api/biscuit_wardrive/v1/live"
SCHEMA = "cookiejar.lines"
MAX_LINE_BYTES = 1024
#: A batch goes when it has so many lines, or its first line is so old.
BATCH_LINES = 200
BATCH_BYTES = 128 * 1024
BATCH_SECONDS = 2.0
#: What is kept while there is no link. After that the oldest go, and it is said how many.
MAX_KEPT = 200_000
ANSWER_SECONDS = 60.0
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # of RFC 6455, for everybody


class Refused(Exception):
    """The receiver will not have this, however often it is sent."""


class Later(Exception):
    """Not now. ``after`` is how many seconds to wait at least."""

    def __init__(self, why: str, after: float = 0.0) -> None:
        super().__init__(why)
        self.after = after


def say(text: str) -> None:
    print(f"cookie_jar_send: {text}", file=sys.stderr, flush=True)


class Link:
    """A WebSocket, with as much of RFC 6455 as this needs."""

    def __init__(self, address: str, token: str, certificate: str | None) -> None:
        url = urlsplit(address)
        host, port = url.hostname or "", url.port or 443
        context = ssl.create_default_context(cafile=certificate)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        if certificate:
            # The file is the whole list: exactly this receiver, whatever its address is.
            context.check_hostname = False
        plain = socket.create_connection((host, port), timeout=20)
        try:
            self._socket = context.wrap_socket(plain, server_hostname=host)
        except BaseException:
            plain.close()
            raise
        self._socket.settimeout(ANSWER_SECONDS)
        self._read = self._socket.makefile("rb")
        try:
            self._open(f"[{host}]:{port}" if ":" in host else f"{host}:{port}", token)
        except BaseException:
            self.close()
            raise

    def _open(self, host: str, token: str) -> None:
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        self._socket.sendall(
            (
                f"GET {PATH} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                f"Sec-WebSocket-Version: 13\r\nAuthorization: Bearer {token}\r\n\r\n"
            ).encode("ascii")
        )
        status = self._read.readline(1024).split()
        headers: dict[str, str] = {}
        while (line := self._read.readline(8192).strip()) and len(headers) < 100:
            name, _, value = line.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        code = status[1].decode("latin-1") if len(status) > 1 else ""
        if code in ("401", "403", "404", "405"):
            why = {"401": "the token is not known", "404": "it has no live link"}.get(code, "")
            raise Refused(f"the receiver answered {code} {why}".strip())
        if code != "101":
            after = headers.get("retry-after", "")
            raise Later(f"the receiver answered {code}", float(after) if after.isdigit() else 0)
        # nosemgrep - RFC 6455 asks for this one, and it protects nothing
        proof = hashlib.sha1((key + _GUID).encode(), usedforsecurity=False).digest()
        if headers.get("sec-websocket-accept") != base64.b64encode(proof).decode():
            raise Refused("what answered is no WebSocket")

    def send(self, message: dict[str, Any]) -> None:
        self._frame(1, json.dumps(message, separators=(",", ":")).encode("ascii"))

    def _frame(self, kind: int, data: bytes) -> None:
        mask = secrets.token_bytes(4)
        size = len(data)
        head = bytes([0x80 | kind])
        if size < 126:
            head += bytes([0x80 | size])
        elif size < 65536:
            head += struct.pack(">BH", 0x80 | 126, size)
        else:
            head += struct.pack(">BQ", 0x80 | 127, size)
        whole = int.from_bytes(data, "big") ^ int.from_bytes((mask * (size // 4 + 1))[:size], "big")
        self._socket.sendall(head + mask + whole.to_bytes(size, "big"))

    def _exactly(self, size: int) -> bytes:
        data = self._read.read(size)
        if len(data) != size:
            raise Later("the link is lost")
        return data

    def receive(self) -> dict[str, Any]:
        while True:
            first, second = self._exactly(2)
            size = second & 127
            if size == 126:
                (size,) = struct.unpack(">H", self._exactly(2))
            elif size == 127:
                (size,) = struct.unpack(">Q", self._exactly(8))
            if size > 65536 or not first & 0x80 or second & 0x80:
                raise Later("what came is no answer")
            data = self._exactly(size)
            kind = first & 15
            if kind == 9:
                self._frame(10, data)
            elif kind == 8:
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else 0
                if code == 4401:
                    raise Refused("the token was withdrawn")
                if code == 4409:
                    raise Refused("another sender uses the same token")
                raise Later(f"the receiver ended the link ({code})")
            elif kind == 1:
                said = json.loads(data)
                if not isinstance(said, dict):
                    raise Later("what came is no answer")
                return said

    def close(self) -> None:
        self._socket.close()


class Input(threading.Thread):
    """Reads the lines while the link does something else, and keeps them until they are sent."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self._lines: deque[dict[str, Any]] = deque()
        self._changed = threading.Condition()
        self._is_over = False
        self.lost = 0
        self.skipped = 0

    def run(self) -> None:
        for raw in iter(lambda: sys.stdin.buffer.readline(MAX_LINE_BYTES + 1), b""):
            line = self._line(raw)
            if line is None:
                continue
            with self._changed:
                self._lines.append(line)
                if len(self._lines) > MAX_KEPT:
                    self._lines.popleft()
                    self.lost += 1
                self._changed.notify()
        with self._changed:
            self._is_over = True
            self._changed.notify()

    def _line(self, raw: bytes) -> dict[str, Any] | None:
        """A line as an object that says when it was heard. Other output of a board is none."""
        try:
            line = json.loads(raw)
        except (ValueError, RecursionError):
            line = None
        if not isinstance(line, dict) or not isinstance(line.get("t"), str):
            self.skipped += bool(raw.strip())
            return None
        if line["t"] in ("hello", "status", "error"):
            return None
        line.setdefault("ts", time.time_ns() // 1_000_000)
        return line

    def batch(self) -> list[dict[str, Any]]:
        """The next lines, or none once the input has ended and everything was handed out."""
        with self._changed:
            while not self._lines and not self._is_over:
                self._changed.wait()
            until = time.monotonic() + BATCH_SECONDS
            while len(self._lines) < BATCH_LINES and not self._is_over:
                if not self._changed.wait(max(0.0, until - time.monotonic())):
                    break
            some: list[dict[str, Any]] = []
            size = 0
            while self._lines and len(some) < BATCH_LINES:
                size += len(json.dumps(self._lines[0])) + 1
                if some and size > BATCH_BYTES:
                    break
                some.append(self._lines.popleft())
            return some


class Sender:
    def __init__(self, arguments: argparse.Namespace, token: str, source: Input) -> None:
        self._arguments = arguments
        self._token = token
        self._input = source
        self._session = secrets.token_urlsafe(24)
        self._number = 0
        #: What was taken from the input and is not confirmed.
        self._batch: list[dict[str, Any]] = []
        self.stored = self.thinned = self.not_taken = 0

    @property
    def is_waiting(self) -> bool:
        return bool(self._batch)

    def run(self) -> None:
        wait = 1.0
        while True:
            before = self._number
            try:
                self._send_all()
                return
            except Later as err:
                why, after = str(err), err.after
            except ssl.SSLCertVerificationError as err:
                raise Refused(
                    f"the certificate is not the right one ({err.verify_message})"
                ) from None
            except (OSError, ValueError) as err:
                why, after = str(err) or type(err).__name__, 0.0
            if self._number != before:
                wait = 1.0
            wait = max(after, wait)
            say(f"{why}; trying again in {wait:.0f} s")
            time.sleep(wait + secrets.randbelow(1000) / 1000)
            wait = min(300.0, wait * 2)

    def _send_all(self) -> None:
        link = Link(self._arguments.address, self._token, self._arguments.certificate)
        try:
            hello = {"schema": SCHEMA, "v": 1, "t": "hello", "session": self._session}
            link.send(hello | {"fw": self._arguments.program})
            welcome = self._expect(link, "welcome")
            if welcome.get("next") == self._number + 1:
                self._confirmed({})  # it was stored, and only the answer was lost
            while self._batch or (batch := self._input.batch()):
                self._batch = self._batch or batch
                link.send({"t": "lines", "n": self._number, "lines": self._batch})
                self._confirmed(self._expect(link, "stored"))
            link.send({"t": "end"})
            self._expect(link, "ended")
        finally:
            link.close()

    def _confirmed(self, said: dict[str, Any]) -> None:
        self._number += 1
        self._batch = []
        self.stored += said.get("kept", 0)
        self.thinned += said.get("thinned", 0)
        self.not_taken += said.get("skipped", 0)

    @staticmethod
    def _expect(link: Link, kind: str) -> dict[str, Any]:
        said = link.receive()
        if said.get("t") == kind:
            return said
        code = str(said.get("code", "unknown answer"))
        if "after" in said:
            raise Later(code, float(said["after"]))
        raise Refused(code)


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Send device lines to The Cookie Jar while they are being heard.",
        epilog="The token is read from COOKIE_JAR_TOKEN or a file, never from the command line.",
    )
    parser.add_argument("address", help="https://host:port, as Upload nodes shows it")
    parser.add_argument("--certificate", help="the receiver's certificate, from Upload nodes")
    parser.add_argument("--token-file", help="a file with the token and nothing else")
    parser.add_argument("--program", default="cookie_jar_send", help="what does the listening")
    arguments = parser.parse_args()
    if urlsplit(arguments.address).scheme != "https":
        parser.error("the address has to begin with https://")
    return arguments


def main() -> NoReturn:
    arguments = _arguments()
    token = os.environ.get("COOKIE_JAR_TOKEN", "")
    if arguments.token_file:
        token = Path(arguments.token_file).read_text("ascii")
    if not (token := token.strip()) or not token.isprintable() or not token.isascii():
        say("no token: set COOKIE_JAR_TOKEN or name a file with --token-file")
        sys.exit(2)
    source = Input()
    source.start()
    sender = Sender(arguments, token, source)
    code = 0
    try:
        sender.run()
    except Refused as err:
        say(str(err))
        code = 2
    except KeyboardInterrupt:
        code = 1 if sender.is_waiting else 0
    say(
        f"{sender.stored} lines stored, {sender.thinned} left out as repeats, "
        f"{sender.not_taken + source.skipped} not understood, {source.lost} lost for want of room"
    )
    sys.exit(code or (1 if source.lost else 0))


if __name__ == "__main__":
    main()
