"""What every service of the platform does the same way: settings, log, stop."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import logging
import os
import platform
import signal
import socket
import sys
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping
from pathlib import Path
from typing import Any, Final, NamedTuple

from .alive import answering
from .confine import only_sockets

_LEVELS: Final = ("DEBUG", "INFO", "WARNING", "ERROR")


class ConfigError(Exception):
    """A setting of the service is wrong. The service does not start."""


class Paths(NamedTuple):
    """Where the services of one machine find the database and each other."""

    state: Path
    run: Path

    @classmethod
    def read(cls, environment: Mapping[str, str]) -> Paths:
        paths = cls(
            state=Path(environment.get("SDR_STATE_DIR", "/var/lib/sdr")),
            run=Path(environment.get("SDR_RUN_DIR", "/run/sdr")),
        )
        for path in paths:
            if not path.is_absolute():
                raise ConfigError(f"not an absolute path: {path}")
        return paths

    @property
    def recordings(self) -> Path:
        """Where the files of the recordings are."""
        return self.state / "recordings"

    @property
    def controller_socket(self) -> Path:
        """Where ``api`` reaches the controller. Each socket has its own folder,
        because the folder decides who can come near."""
        return self.run / "controller" / "api.sock"

    @property
    def local_socket(self) -> Path:
        """Where ``sdrctl`` reaches the controller."""
        return self.run / "local" / "sdrctl.sock"

    @property
    def api_socket(self) -> Path:
        """Where ``web`` reaches the api."""
        return self.run / "api" / "web.sock"

    @property
    def node_socket(self) -> Path:
        """Where ``dsp`` reaches the controller. On a machine that has joined another one,
        ``uplink`` listens there in its place."""
        return self.run / "node" / "controller.sock"

    @property
    def scanner_socket(self) -> Path:
        """Where ``scanner`` reaches the controller."""
        return self.run / "scanner" / "controller.sock"

    @property
    def gate_socket(self) -> Path:
        """Where ``gate`` reaches the controller."""
        return self.run / "gate" / "controller.sock"

    @property
    def serial_socket(self) -> Path:
        """Where the controller reaches the bridge of the app, which works with the serial
        devices of gateways."""
        return self.run / "serial" / "bridge.sock"

    @property
    def facts_socket(self) -> Path:
        """Where ``mqtt`` reaches the controller."""
        return self.run / "mqtt" / "controller.sock"

    def decoder_socket(self, kind: str) -> Path:
        """Where the decoder of this kind reaches ``dsp``."""
        return self.run / f"decoder-{kind}" / "dsp.sock"

    def agent_socket(self, agent: str) -> Path:
        """Where ``dsp`` reaches an agent."""
        return self.run / agent / "dsp.sock"

    def samples_socket(self, agent: str, run: int) -> Path:
        """Where ``dsp`` gets the samples of a radio, as long as it is open."""
        return self.run / agent / f"samples-{run}.sock"


def in_home_assistant(environment: Mapping[str, str]) -> bool:
    """Whether the platform lies inside the app of Home Assistant. People have signed in there,
    and nobody gives a password here."""
    how = environment.get("SDR_SIGN_IN", "password")
    if how not in ("password", "home-assistant"):
        raise ConfigError("SDR_SIGN_IN is not one of password, home-assistant")
    return how == "home-assistant"


def machine_name() -> str:
    """What kind of machine this is, and not which one."""
    return f"{platform.system()} {platform.machine()}"[:80]


def is_on(environment: Mapping[str, str], name: str) -> bool:
    """A setting that is ``on`` or ``off``, and ``off`` if nobody says anything."""
    value = environment.get(name, "off")
    if value not in ("on", "off"):
        raise ConfigError(f"{name} is not one of on, off")
    return value == "on"


class _AsJson(logging.Formatter):
    """One object in each line, for a program that collects logs."""

    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": dt.datetime.fromtimestamp(record.created, dt.UTC).isoformat(
                "T", "milliseconds"
            ),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            line["failure"] = self.formatException(record.exc_info)
        return json.dumps(line, ensure_ascii=False)


def configure_log(environment: Mapping[str, str]) -> None:
    """Log to the error output, where the container's log is taken from."""
    level = environment.get("SDR_LOG_LEVEL", "INFO").upper()
    if level not in _LEVELS:
        raise ConfigError(f"SDR_LOG_LEVEL is not one of {', '.join(_LEVELS)}")
    form = environment.get("SDR_LOG_FORMAT", "text")
    if form not in ("text", "json"):
        raise ConfigError("SDR_LOG_FORMAT is not one of text, json")
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        _AsJson()
        if form == "json"
        else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logging.basicConfig(level=level, handlers=[handler], force=True)


async def until_stopped(started: Callable[[], Awaitable[None]] | None = None) -> None:
    """Wait for the signal by which a container is stopped."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    if started is not None:
        await started()
    await stop.wait()


async def work_until_stopped(work: Coroutine[Any, Any, None]) -> None:
    """Do this until it fails, or until the process is told to stop."""
    working = asyncio.create_task(work)
    stopped = asyncio.create_task(until_stopped())
    try:
        await asyncio.wait({working, stopped}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopped.cancel()
        working.cancel()
        done = await asyncio.gather(working, stopped, return_exceptions=True)
    if isinstance(done[0], Exception):
        raise done[0]


def run(
    name: str,
    service: Callable[[Mapping[str, str]], Awaitable[None]],
    *,
    others: Callable[[Mapping[str, str]], Iterable[int]] = lambda _: (),
) -> int:
    """Run a service to its end. 0 after a stop, 1 after a failure, 2 if misconfigured.

    Every service opens Unix sockets. ``others`` says which kinds of sockets this one needs
    besides, with these settings. No other kind can be opened from here on.
    """
    log = logging.getLogger(name)
    try:
        configure_log(os.environ)
        # What a service creates is for its own user unless it says otherwise.
        os.umask(0o077)
        if not only_sockets(socket.AF_UNIX, *others(os.environ)):
            log.warning("this machine does not limit the sockets of a program")
        asyncio.run(_as_coroutine(service))
    except ConfigError as exc:
        print(f"{name}: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0
    except Exception:
        log.exception("%s stopped", name)
        return 1
    return 0


async def _as_coroutine(service: Callable[[Mapping[str, str]], Awaitable[None]]) -> None:
    async with answering() if is_on(os.environ, "SDR_HEALTH") else contextlib.nullcontext():
        await service(os.environ)
