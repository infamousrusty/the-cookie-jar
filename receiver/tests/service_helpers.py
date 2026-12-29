"""Shared harness for the receiver service tests.

Same self-contained style as the bridge's web UI tests: each test drives a real
aiohttp server inside ``asyncio.run``, so the suite needs only pytest and
aiohttp, with no async plug-in.
"""

from __future__ import annotations

import asyncio
import ctypes
import platform
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from wardrive_receiver.service.ingest import INGEST_PATH
from wardrive_receiver.service.live_port import build_port_app
from wardrive_receiver.service.receiver import Receiver
from wardrive_receiver.service.settings import (
    AdminConfig,
    IngestConfig,
    ServiceConfig,
    StorageConfig,
)

CSV_UPLOAD = (
    b"WigleWifi-1.6,appRelease=1.0,model=Biscuit\n"
    b"MAC,SSID,Type,FirstSeen,CurrentLatitude,CurrentLongitude,RSSI,AccuracyMeters\n"
    b"AA:BB:CC:DD:EE:FF,test-network,WIFI,2026-10-12 00:01:00,54.5,-1.1,-58,8\n"
    b"10:20:30:40:50:60,unnamed,BLE,2026-10-12 00:01:01,,, -83,\n"
)
STREAM_UPLOAD = b"DATA:AP:MyNet,aa:bb:cc:dd:ee:ff,36,-40,[WPA2-PSK]\n"

__all__ = [
    "CSV_UPLOAD",
    "INGEST_PATH",
    "STREAM_UPLOAD",
    "bearer",
    "cleanup",
    "kernel_filters_system_calls",
    "make_config",
    "run",
    "short_directory",
    "with_ingest",
]


def kernel_filters_system_calls() -> bool:
    """Whether the kernel under this machine has seccomp filters, asked without setting
    one. An emulated CPU (QEMU's user mode) has none."""
    number = {"x86_64": 317, "aarch64": 277}.get(platform.machine())
    if sys.platform != "linux" or number is None:
        return False
    get_action_avail, allow = ctypes.c_long(2), ctypes.c_uint32(0x7FFF0000)
    libc = ctypes.CDLL(None)
    return libc.syscall(ctypes.c_long(number), get_action_avail, 0, ctypes.byref(allow)) == 0


def run(coroutine: Awaitable[Any]) -> Any:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


def short_directory() -> Path:
    """A private directory with a short path, for Unix sockets (108-byte limit)."""
    return Path(tempfile.mkdtemp(prefix="rx-"))


def make_config(tmp_path: Path, *, max_archive_bytes: int | None = None, **ingest: Any) -> Any:
    """A configuration for tests: loopback, any free port, TLS not required, and no room
    kept free on the disk, which is not the receiver's own here.

    Built directly from the dataclasses, so a test can set a value the file
    loader would refuse (a tiny payload cap, port 0).
    """
    settings: dict[str, Any] = {"host": "127.0.0.1", "port": 0, "require_https": False}
    settings.update(ingest)
    storage = StorageConfig(data_dir=tmp_path / "data", min_free_bytes=0)
    if max_archive_bytes is not None:
        storage = replace(storage, max_archive_bytes=max_archive_bytes)
    return ServiceConfig(
        ingest=IngestConfig(**settings),
        storage=storage,
        admin=AdminConfig(socket=tmp_path / "run" / "admin.sock"),
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def with_ingest(
    config: ServiceConfig,
    body: Callable[[TestClient, Receiver], Awaitable[Any]],
) -> Any:
    """Start a receiver and its upload endpoint, run ``body``, tear both down."""
    receiver = Receiver(config)
    await receiver.start()
    client = TestClient(TestServer(build_port_app(receiver, config.ingest)))
    await client.start_server()
    try:
        return await body(client, receiver)
    finally:
        await client.close()
        await receiver.stop()


def cleanup(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
