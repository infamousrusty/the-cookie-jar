"""Run the receiver: the upload listener, the admin socket, and their lifetime."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import ssl
import stat
import sys
from collections.abc import Callable
from pathlib import Path

from aiohttp import web

from .admin import build_admin_app
from .confine import network_sockets_only
from .errors import Unavailable
from .ingest import build_ingest_app
from .receiver import Receiver
from .settings import CertificateError, ConfigError, ServiceConfig

_LOGGER = logging.getLogger(__name__)

# Seconds after which a thread that computes lets another one run. A question about the
# index gives way many times, and each time it wants to go on it waits this long for the
# thread that stores an upload. With Python's own 5 ms it took three times as long.
THREAD_TURN = 0.0005

# Seconds between checks for a renewed TLS certificate.
CERTIFICATE_CHECK_INTERVAL = 300.0
# Seconds before a connection that is idle, or has only sent part of a request,
# is closed. This is what stops a client holding sockets open for nothing, and
# it relies on aiohttp 3.14.4 or newer: earlier releases only start this timer
# after a first complete request (measured; see receiver/requirements.txt).
IDLE_TIMEOUT = 15.0
# How long in-flight uploads get to finish when the service is told to stop.
SHUTDOWN_GRACE = 30.0
# Retention runs shortly after start, so a service that is restarted often
# still purges, and then hourly. The period is counted in days, so an hour is
# the most an expired upload outlives it by.
MAINTENANCE_FIRST_RUN = 60.0
MAINTENANCE_INTERVAL = 3600.0


def build_tls_context(certificate: Path, key: Path) -> ssl.SSLContext:
    """A server context: TLS 1.2 or newer, the interpreter's vetted cipher list."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(certificate, key)
    except (OSError, ssl.SSLError) as err:
        raise CertificateError(f"cannot load the TLS certificate or key: {err}") from err
    return context


def prepare_socket_path(path: Path) -> None:
    """Make sure the admin socket can only be created somewhere private.

    The socket's own mode is set after it is bound, so the directory is what
    protects it in between. A directory other users can enter is refused.
    """
    directory = path.parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.stat()
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ConfigError(
            f"admin socket directory {directory} must be owned by the service user "
            "and closed to everyone else (mode 0700)"
        )
    try:
        existing = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(existing.st_mode):
        raise ConfigError(f"{path} exists and is not a socket")
    # A socket left by a previous run. Nothing is listening on it: the
    # directory is private and this is the only service that binds there.
    path.unlink()


class Service:
    """The receiver and its two listeners, started and stopped together.

    ``confine``: called between the two. What it takes from this process is taken for
    good, so only a process that is nothing but the receiver passes one.
    """

    def __init__(self, config: ServiceConfig, confine: Callable[[], bool] | None = None) -> None:
        self.config = config
        self._confine = confine
        self.receiver = Receiver(config)
        self._ingest_runner: web.AppRunner | None = None
        self._admin_runner: web.AppRunner | None = None
        self._tls_context: ssl.SSLContext | None = None
        self._certificate_stamp: tuple[int, int] | None = None
        self._certificate_task: asyncio.Task[None] | None = None
        self._maintenance_task: asyncio.Task[None] | None = None
        self.ingest_port: int | None = None

    async def start(self) -> None:
        ingest = self.config.ingest
        if ingest.tls_cert is not None and ingest.tls_key is not None:
            self._tls_context = build_tls_context(ingest.tls_cert, ingest.tls_key)
            self._certificate_stamp = self._stamp()
        prepare_socket_path(self.config.admin.socket)
        await self.receiver.start()
        try:
            await self._start_listeners()
        except BaseException:
            await self.stop()
            raise

    async def _start_listeners(self) -> None:
        ingest = self.config.ingest
        # The admin socket first: it is how the service is inspected, and it
        # must exist before the port that accepts traffic does.
        self._admin_runner = web.AppRunner(build_admin_app(self.receiver), access_log=None)
        await self._admin_runner.setup()
        await web.UnixSite(self._admin_runner, str(self.config.admin.socket)).start()
        os.chmod(self.config.admin.socket, 0o600)
        if self._confine is not None:
            if self._confine():
                _LOGGER.info("from here on the receiver can open sockets to the network only")
            else:
                _LOGGER.warning(
                    "this system does not keep the receiver from opening other sockets than "
                    "those to the network"
                )

        self._ingest_runner = web.AppRunner(
            build_ingest_app(self.receiver, ingest),
            # No access log: it would record every client address. The service
            # logs what it accepts and what it locks out.
            access_log=None,
            keepalive_timeout=IDLE_TIMEOUT,
            # After a refusal, read and discard an in-flight body for this long
            # before closing, so the client can still read the response.
            lingering_time=2.0,
            max_line_size=4096,
            max_field_size=4096,
            # Bodies are taken as sent; see the Content-Encoding check.
            auto_decompress=False,
            shutdown_timeout=SHUTDOWN_GRACE,
        )
        await self._ingest_runner.setup()
        site = web.TCPSite(
            self._ingest_runner,
            ingest.host,
            ingest.port,
            ssl_context=self._tls_context,
            backlog=64,
        )
        await site.start()
        addresses = self._ingest_runner.addresses
        self.ingest_port = int(addresses[0][1]) if addresses else ingest.port
        if self._tls_context is not None:
            self._certificate_task = asyncio.create_task(self._watch_certificate())
        self._maintenance_task = asyncio.create_task(self._maintain())
        if self._tls_context is not None:
            transport = "TLS"
        elif ingest.require_https:
            transport = "plain HTTP behind a trusted TLS proxy"
        else:
            transport = "plain HTTP, TLS not required"
        _LOGGER.info(
            "upload listener on %s port %d (%s); admin socket %s",
            ingest.host,
            self.ingest_port,
            transport,
            self.config.admin.socket,
        )
        if not ingest.require_https:
            _LOGGER.warning(
                "ingest.require_https is off: bearer tokens and captures may cross the "
                "network unencrypted"
            )

    def _stamp(self) -> tuple[int, int] | None:
        ingest = self.config.ingest
        if ingest.tls_cert is None or ingest.tls_key is None:
            return None
        try:
            return ingest.tls_cert.stat().st_mtime_ns, ingest.tls_key.stat().st_mtime_ns
        except OSError:
            return None

    def reload_certificate_if_changed(self) -> bool:
        """Load a renewed certificate into the live context. True if reloaded.

        New handshakes use it; established connections are untouched. A file
        that cannot be loaded (a renewal caught half-written) leaves the old
        certificate in service and is retried at the next check.
        """
        ingest = self.config.ingest
        stamp = self._stamp()
        if (
            self._tls_context is None
            or ingest.tls_cert is None
            or ingest.tls_key is None
            or stamp is None
            or stamp == self._certificate_stamp
        ):
            return False
        try:
            self._tls_context.load_cert_chain(ingest.tls_cert, ingest.tls_key)
        except (OSError, ssl.SSLError) as err:
            _LOGGER.error("renewed TLS certificate not loaded, keeping the old one: %s", err)
            return False
        self._certificate_stamp = stamp
        _LOGGER.info("TLS certificate reloaded")
        return True

    async def _watch_certificate(self) -> None:
        while True:
            await asyncio.sleep(CERTIFICATE_CHECK_INTERVAL)
            # On the loop thread on purpose: the context is in use by the
            # listener there, and this reads two small local files.
            self.reload_certificate_if_changed()

    async def _maintain(self) -> None:
        delay = MAINTENANCE_FIRST_RUN
        while True:
            await asyncio.sleep(delay)
            delay = MAINTENANCE_INTERVAL
            try:
                await self.receiver.purge_expired()
            except Unavailable as err:
                _LOGGER.error("retention did not run, and is tried again: %s", err.code)
            except Exception:
                # Deliberately broad: retention is a standing obligation, and
                # one failed run must not be the last run.
                _LOGGER.exception("retention run failed; it will be tried again")

    async def stop(self) -> None:
        if self._certificate_task is not None:
            self._certificate_task.cancel()
            await asyncio.gather(self._certificate_task, return_exceptions=True)
            self._certificate_task = None
        # Nothing is to wait for a backup any more.
        self.receiver.end_backup()
        # Stop taking uploads, let the ones in flight finish, then close the
        # admin socket and the worker pool.
        for runner in (self._ingest_runner, self._admin_runner):
            if runner is not None:
                await runner.cleanup()
        self._ingest_runner = self._admin_runner = None
        self.config.admin.socket.unlink(missing_ok=True)
        # After the listeners, so a retention batch never overlaps an upload
        # that is still finishing. A batch already on the worker pool runs to
        # its end: the pool is drained by receiver.stop().
        if self._maintenance_task is not None:
            self._maintenance_task.cancel()
            await asyncio.gather(self._maintenance_task, return_exceptions=True)
            self._maintenance_task = None
        await self.receiver.stop()


async def run(config: ServiceConfig) -> None:
    """Serve until SIGTERM or SIGINT."""
    sys.setswitchinterval(THREAD_TURN)
    service = Service(config, confine=network_sockets_only)
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stopping.set)
    await service.start()
    try:
        await stopping.wait()
        _LOGGER.info("shutting down")
    finally:
        await service.stop()
