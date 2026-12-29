"""The app's end of the way from the gateway: joining, and what comes and goes then.

It answers as docs/sdr/API_REFERENCE.md says, with nothing behind it.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

from vm import HOST, run

PORT: Final = 8444
CODE: Final = "cje_" + "c" * 43
KEY: Final = "cjn_" + "k" * 43
_ACCEPT: Final = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class AppGate:
    def __init__(self, folder: Path) -> None:
        folder.mkdir()
        self.codes = [CODE]
        self.asked: list[tuple[str, str]] = []
        #: What was said on which way: ``serial`` is the guard of the serial devices, ``node``
        #: and ``media`` the signal processing for the radios.
        self.heard: list[tuple[str, bytes]] = []
        self.saying = threading.Lock()
        self.node: Any = None
        certificate, key = folder / "tls.crt", folder / "tls.key"
        run(
            *("openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256"),
            *("-nodes", "-days", "2", "-subj", "/CN=only for this test"),
            *("-keyout", key, "-out", certificate),
        )
        self._certificate = certificate.read_text()
        #: The certificate is valid from here on. The clock of a machine that has just started
        #: can be some seconds behind.
        self.valid_from = time.time()
        gate = self

        class Answers(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_: Any) -> None: ...

            def do_POST(self) -> None:
                asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                gate.asked.append((self.path, asked["code"]))
                if asked["code"] in gate.codes:
                    gate.codes.remove(asked["code"])
                    self._say(200, {"node_id": "n_" + "0" * 26, "key": KEY})
                else:
                    self._say(403, {"error": {"code": "join_refused"}})

            def _say(self, status: int, answer: dict[str, Any]) -> None:
                body = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _messages(self) -> Iterator[bytes]:
                """What the gateway says, each in one piece, until it goes."""
                while head := self.rfile.read(2):
                    kind, size = head[0] & 0x0F, head[1] & 0x7F
                    assert head[0] & 0x80 and head[1] & 0x80
                    if size > 125:
                        size = int.from_bytes(self.rfile.read(2 if size == 126 else 8), "big")
                    mask = self.rfile.read(4)
                    said = bytes(
                        byte ^ mask[at % 4] for at, byte in enumerate(self.rfile.read(size))
                    )
                    if kind == 8:
                        return
                    if kind == 9:
                        self.say(said, kind=10)
                    else:
                        yield said

            def say(self, text: bytes, kind: int = 1) -> None:
                assert len(text) < 1 << 16
                size = bytes((len(text),)) if len(text) < 126 else b"\x7e" + len(text).to_bytes(2)
                with gate.saying:
                    self.wfile.write(bytes((0x80 | kind,)) + size + text)
                    self.wfile.flush()

            def do_GET(self) -> None:
                gate.asked.append((self.path, self.headers["Authorization"]))
                mark = (self.headers["Sec-WebSocket-Key"] + _ACCEPT).encode()
                self.send_response(101)
                self.send_header("Upgrade", "websocket")
                self.send_header("Connection", "Upgrade")
                self.send_header(
                    "Sec-WebSocket-Accept",
                    base64.b64encode(hashlib.sha1(mark, usedforsecurity=False).digest()).decode(),
                )
                self.end_headers()
                if self.path.endswith("/node"):
                    self.say(b'{"type":"from far away"}')  # of no kind that a gateway knows
                    gate.node = self
                for said in self._messages():
                    gate.heard.append((self.path.rpartition("/")[2], said))
                self.close_connection = True

        self._server = http.server.ThreadingHTTPServer((HOST, PORT), Answers)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certificate, key)
        self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def text(self, **changes: Any) -> str:
        """What the app shows to somebody who adds a machine."""
        holds = {
            "url": f"https://{HOST}:{PORT}",
            "authority": self._certificate,
            "pinned": True,
            "code": CODE,
        }
        raw = json.dumps(holds | changes).encode()
        return "cookie-jar-sdr." + base64.urlsafe_b64encode(raw).decode().rstrip("=")

    def said(self, way: str) -> list[dict[str, Any]]:
        return [json.loads(text) for name, text in self.heard if name == way]

    def last(self, kind: str) -> dict[str, Any]:
        """The newest message of this kind about the radios, or an empty one."""
        return next((one for one in reversed(self.said("node")) if one["type"] == kind), {})

    def tell(self, **message: Any) -> None:
        """Something for the radios."""
        self.node.say(json.dumps(message).encode())

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
