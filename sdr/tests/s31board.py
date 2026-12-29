"""An ESP32-S31 with the streaming firmware, on the network of this machine.

Made after the firmware's own description of its two ways (``docs/s31-streaming.md`` of
ESP-SDR): settings as JSON over HTTP, samples as packets over UDP to whoever has asked.
"""

from __future__ import annotations

import http.server
import json
import socket
import struct
import threading
import time

import numpy as np

SIGNAL_HZ = 2_442_300_000
_PAIRS = 672
#: Packets that go out at once. A real board sends them one by one.
_AT_ONCE = 60


class S31:
    """The board. ``loses`` leaves out so many packets once the count of them is reached,
    and ``at`` is the address that it has. One that this machine only gets later is found
    by listening at all of them."""

    def __init__(
        self, *, gain_max=69, loses=None, damages=False, other_protocol=False, at="127.0.0.1"
    ) -> None:
        self.state = {
            **{"product": "ESP-SDR RX", "protocol": 1 if other_protocol else 2},
            **{"transport": "idle", "epoch": 0, "frequency": 2_412_000_000, "rate": 4_000_000},
            **{"gain": 30, "agc": 0, "gain_max": gain_max, "bandwidth": 0, "dc_correction": 1},
            "time_us": 1_000_000,
        }
        self.asked: list[dict[str, object]] = []
        self._loses, self._damages = loses, damages
        self._to: tuple[str, int] | None = None
        self._lock = threading.Lock()
        self._over = threading.Event()
        board = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                pass

            def do_POST(self) -> None:  # the name is that of the library
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                said, status = board.ask(json.loads(raw), self.client_address[0])
                self.send_response(status)
                self.send_header("Content-Length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)

        self._server = http.server.ThreadingHTTPServer(
            (at if at.startswith("127.") else "", 0), Handler
        )
        self._server.daemon_threads = True
        self.at = at
        self.port = self._server.server_address[1]
        self._threads = [
            threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True),
            threading.Thread(target=self._send, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def __enter__(self) -> S31:
        return self

    def __exit__(self, *_: object) -> None:
        self._over.set()
        self._server.shutdown()
        self._server.server_close()
        for thread in self._threads:
            thread.join(5)

    @property
    def entry(self) -> str:
        return f"driver=espsdr,host={self.at},http_port={self.port}"

    def ask(self, wanted: dict[str, object], who: str) -> tuple[bytes, int]:
        with self._lock:
            self.asked.append(wanted)
            state = self.state
            if wanted.get("frequency", 2_150_000_000) % 1_000_000:  # type: ignore[operator]
                return b'{"error":"Invalid frequency"}', 400
            if wanted["op"] in ("configure", "start", "stop"):
                state["epoch"] += 1  # type: ignore[operator]
                state |= {key: value for key, value in wanted.items() if key in state}
            if wanted["op"] == "start":
                state["transport"] = "ethernet"
                self._to = (who, int(wanted["port"]))  # type: ignore[call-overload]
            elif wanted["op"] == "stop":
                state["transport"], self._to = "idle", None
            return json.dumps(state).encode(), 200

    def _send(self) -> None:
        line = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        epoch, count, began = -1, 0, 0.0
        generator = np.random.default_rng(1)
        while not self._over.is_set():
            with self._lock:
                state, to = dict(self.state), self._to
            if to is None:
                time.sleep(0.005)
                continue
            if state["epoch"] != epoch:
                epoch, count, began = state["epoch"], 0, time.monotonic()
            rate = state["rate"]
            first = count * _PAIRS
            wait = began + first / rate - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            places = np.arange(first, first + _AT_ONCE * _PAIRS)
            turn = 2j * np.pi * ((SIGNAL_HZ - state["frequency"]) / rate) * places
            level = 12.8 * 10 ** ((state["gain"] - 30) / 20)
            noise = generator.normal(0, 0.5, (2, len(places)))
            sound = level * np.exp(turn) + noise[0] + 1j * noise[1]
            raw = np.empty(2 * len(places), np.int8)
            raw[0::2] = np.clip(np.round(sound.real), -128, 127)
            raw[1::2] = np.clip(np.round(sound.imag), -128, 127)
            for n in range(_AT_ONCE):
                if self._loses and self._loses[0] <= count < sum(self._loses):
                    count += 1
                    continue
                place = count * _PAIRS
                head = struct.pack(
                    *("<4sHHIIQQ", b"FAIL" if self._damages else b"ESR2", 2, 8, epoch, rate),
                    *(place, 1_000_000 + place * 1_000_000 // rate),
                )
                line.sendto(head + raw[2 * n * _PAIRS :][: 2 * _PAIRS].tobytes(), to)
                count += 1
        line.close()
