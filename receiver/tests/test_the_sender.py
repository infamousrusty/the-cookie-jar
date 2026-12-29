"""The sender for scripts, run as its own program against a receiver with its own certificate."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import ssl
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("aiohttp")

from aiohttp import web
from service_helpers import make_config, run

from wardrive_receiver.service.live_port import build_port_app
from wardrive_receiver.service.receiver import Receiver

SENDER = Path(__file__).parents[1] / "tools" / "cookie_jar_send.py"
pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")


def _certificate(folder: Path, name: str) -> tuple[Path, Path]:
    certificate, key = folder / f"{name}.pem", folder / f"{name}.key"
    command = "openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2"
    subprocess.run(
        [*command.split(), "-subj", f"/CN={name}", "-keyout", str(key), "-out", str(certificate)],
        check=True,
        capture_output=True,
    )
    return certificate, key


def _line(number: int) -> bytes:
    line = {"t": "ble", "mac": f"02:00:00:00:{number >> 8:02X}:{number & 255:02X}", "rssi": -70}
    return json.dumps(line).encode() + b"\n"


class _Port:
    """The receiver's port, which can go away and come back under the same number."""

    def __init__(self, receiver, tls):
        self._receiver, self._tls = receiver, tls
        self.number = 0

    async def open(self):
        app = build_port_app(self._receiver, self._receiver.config.ingest)
        self._runner = web.AppRunner(app, shutdown_timeout=0.2)
        await self._runner.setup()
        site = web.TCPSite(
            self._runner, "127.0.0.1", self.number, ssl_context=self._tls, reuse_address=True
        )
        await site.start()
        self.number = site._server.sockets[0].getsockname()[1]

    async def close(self):
        await self._runner.cleanup()


def _with_port(tmp_path, body):
    async def whole():
        certificate, key = _certificate(tmp_path, "the-cookie-jar.internal")
        tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        tls.load_cert_chain(certificate, key)
        receiver = Receiver(make_config(tmp_path, require_https=True))
        await receiver.start()
        port = _Port(receiver, tls)
        await port.open()

        async def sender(token, trusted=certificate):
            return await asyncio.create_subprocess_exec(
                sys.executable,
                str(SENDER),
                f"https://127.0.0.1:{port.number}",
                "--certificate",
                str(trusted),
                stdin=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "COOKIE_JAR_TOKEN": token},
            )

        try:
            await body(receiver, port, sender)
        finally:
            await port.close()
            await receiver.stop()

    run(whole())


async def _stored(receiver) -> int:
    await receiver.live.tidy(everything=True)
    return receiver.database.stats_sync()["observations"]


def test_what_comes_in_is_in_the_index_and_the_sender_says_so(tmp_path):
    async def body(receiver, _port, sender):
        _, token = await receiver.add_source("Script")
        process = await sender(token)
        some = b'{"schema":"cookiejar.lines","v":1,"t":"hello"}\nboot: ready\n'
        some += b"".join(_line(number) for number in range(1000)) + _line(5)
        some += b'{"t":"ble","mac":"nobody"}\n'
        _, said = await asyncio.wait_for(process.communicate(some), 30)
        assert process.returncode == 0, said
        assert b"1000 lines stored, 1 left out as repeats, 2 not understood, 0 lost" in said
        assert await _stored(receiver) == 1000

    _with_port(tmp_path, body)


def test_what_was_heard_while_the_receiver_was_away_comes_afterwards(tmp_path):
    async def body(receiver, port, sender):
        _, token = await receiver.add_source("Script")
        process = await sender(token)
        process.stdin.write(b"".join(_line(number) for number in range(300)))
        await process.stdin.drain()
        for _ in range(100):
            if receiver.live.snapshot()["sessions"]:
                break
            await asyncio.sleep(0.05)
        await port.close()
        process.stdin.write(b"".join(_line(number) for number in range(300, 600)))
        await process.stdin.drain()
        await asyncio.sleep(1)
        await port.open()
        _, said = await asyncio.wait_for(process.communicate(), 60)
        assert process.returncode == 0, said
        assert b"trying again" in said
        assert await _stored(receiver) == 600

    _with_port(tmp_path, body)


def test_it_sends_its_token_to_no_other_machine(tmp_path):
    async def body(receiver, _port, sender):
        _, token = await receiver.add_source("Script")
        other, _ = _certificate(tmp_path, "somebody-else")
        process = await sender(token, trusted=other)
        _, said = await asyncio.wait_for(process.communicate(_line(1)), 30)
        assert process.returncode == 2 and b"certificate is not the right one" in said
        assert token.encode() not in said

    _with_port(tmp_path, body)


def test_with_a_wrong_token_it_stops_and_does_not_try_again(tmp_path):
    async def body(_receiver, _port, sender):
        process = await sender("x" * 43)
        _, said = await asyncio.wait_for(process.communicate(_line(1)), 30)
        assert process.returncode == 2 and b"401" in said

    _with_port(tmp_path, body)
