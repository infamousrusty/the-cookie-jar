"""How this app reaches the Home Assistant Supervisor, and what it asks of it.

It asks for the MQTT service that the Supervisor announces (``mqtt_service``); for its
version (``installed_version``, on which rests whether the interface knows who is an
administrator); once for each installation, for an entry for this app in Home Assistant's
sidebar (``offer_sidebar_entry``); and, where somebody wants the radio, for the stick that
goes with it (``radio_sticks.py``). The Supervisor also passes the app's connection to Home
Assistant on (``ha_devices.py``), which takes the same ways.

A broker app that provides MQTT on a Home Assistant host registers its
address and a shared account with the Supervisor; apps that declare the
``mqtt`` service in their manifest may read that entry. This module reads it,
once, and checks its shape. What the bridge then does with it, and what it
refuses, is decided in ``preflight.py``
(docs/architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md).

There are two ways to it (``Access``), and this module is the one place that
knows them. A Supervisor from November 2026 on puts a socket of its own into the
container of every app and names it in ``SUPERVISOR_SOCKET``: whoever opens it is
this app, so nothing secret is sent. Every Supervisor so far also answers at a fixed
name on the host's internal network, over plain HTTP and to the token that it issued
to this container; that way is going to be withdrawn. The socket is taken where there
is one, and the network when it cannot be connected to: only then, so nothing is
asked twice. The token goes nowhere else, and never over the socket. No proxy is used
and no redirect followed: this is a direct ``http.client`` connection, not a URL
opener.

The entry carries a password. It is returned to the caller and is never
logged here, and no error text is built from the response body.

The sidebar entry is the operator's setting ("Show in sidebar" on the app's
page), and Home Assistant leaves it off for every new app. An app may change
its own options and no other's, which needs no extra permission, so this one
switches the entry on the first time it runs. It remembers that it has, and
never does it again: an operator who switches it off has the last word.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import logging
import os
import re
import socket
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .access import SUPERVISOR_WITH_GROUPS

log = logging.getLogger("biscuit_bridge.supervisor")

# What the Supervisor calls them in the container's environment.
SOCKET_ENV = "SUPERVISOR_SOCKET"
TOKEN_ENV = "SUPERVISOR_TOKEN"  # nosec B105 - the name of a variable, not a token
SUPERVISOR_HOST = "supervisor"
SUPERVISOR_PORT = 80
SERVICE_PATH = "/services/mqtt"
OWN_OPTIONS_PATH = "/addons/self/options"
INFO_PATH = "/info"
# Seconds for the whole exchange. The Supervisor is on the same host.
TIMEOUT = 10.0
# The entry is a few hundred bytes. Anything larger is not an entry.
MAX_RESPONSE_BYTES = 16 * 1024

# What a provider (an app's slug) and a broker host may look like. Both end
# up in log lines and in the interface, so neither is taken as it comes.
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# How a version of the Supervisor begins; a development build has more behind it.
_VERSION = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._:-]{0,251}[A-Za-z0-9])?")


class ServiceUnavailable(Exception):
    """The entry could not be read. ``reason`` is one of the constants below."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class NotAsked(ServiceUnavailable):
    """There was no connection to the Supervisor, so it was never asked."""


# Not running under the Supervisor at all: it gave neither a socket nor a token.
NO_SUPERVISOR = "no_supervisor"
# The Supervisor answered: no app provides MQTT on this host.
NOT_ANNOUNCED = "not_announced"
# The Supervisor refused: the app's manifest does not declare the service.
FORBIDDEN = "forbidden"
# No answer, or an answer that is not a service entry.
UNREACHABLE = "unreachable"
MALFORMED = "malformed"


@dataclass(frozen=True)
class Way:
    """One way to the Supervisor: its socket, or its name on the network and a token."""

    socket: str = ""
    token: str = field(default="", repr=False)
    host: str = SUPERVISOR_HOST
    port: int = SUPERVISOR_PORT

    @property
    def name(self) -> str:
        """``socket`` or ``tcp``, for the log and the support diagnostics."""
        return "socket" if self.socket else "tcp"

    @property
    def authority(self) -> str:
        """What a request over this way names as its host."""
        return "localhost" if self.socket else f"{self.host}:{self.port}"


class Access:
    """The ways to the Supervisor that this container has, in the order to try them."""

    def __init__(self, *ways: Way) -> None:
        self.ways = ways
        self.used = ""  # the name of the way that the last connection took

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] = os.environ) -> Access:
        """What the Supervisor gave this container. No ways where there is none."""
        ways = []
        if path := environ.get(SOCKET_ENV):
            ways.append(Way(socket=path))
        if token := environ.get(TOKEN_ENV):
            ways.append(Way(token=token))
        return cls(*ways)

    def took(self, way: Way, failed: str = "") -> None:
        """A connection was made over this way; ``failed`` says why not over the one before."""
        if way.name == self.used:
            return
        self.used = way.name
        if way.socket:
            log.info("reaching the Supervisor over the socket it gave this app")
        else:
            log.info(
                "reaching the Supervisor over the host's internal network, as before%s",
                f" (its socket could not be opened: {failed})" if failed else "",
            )


@dataclass(frozen=True)
class MqttService:
    """The announced broker, as far as it could be validated."""

    provider: str
    host: str
    port: int
    ssl: bool
    username: str
    password: str = field(repr=False)


def _entry(body: bytes) -> dict:
    try:
        document = json.loads(body)
    except ValueError as err:
        raise ServiceUnavailable(MALFORMED, "the answer is not JSON") from err
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, dict):
        raise ServiceUnavailable(MALFORMED, "the answer holds no service entry")
    return data


def _parse(data: dict) -> MqttService:
    # The provider is "addon" on the Supervisor's default API and "app" on
    # its newer one (renamed in 2026.05); either names the app's slug.
    provider = data.get("app", data.get("addon"))
    host, port = data.get("host"), data.get("port")
    username, password = data.get("username", ""), data.get("password", "")
    ssl = data.get("ssl", False)
    if not isinstance(provider, str) or not _SLUG.fullmatch(provider):
        raise ServiceUnavailable(MALFORMED, "the entry does not name the app that provides it")
    if not isinstance(host, str) or not _HOST.fullmatch(host):
        raise ServiceUnavailable(MALFORMED, "the entry's host is not a host name or address")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ServiceUnavailable(MALFORMED, "the entry's port is not a port number")
    if not isinstance(ssl, bool):
        raise ServiceUnavailable(MALFORMED, "the entry's ssl flag is not true or false")
    if not isinstance(username, str) or not isinstance(password, str):
        raise ServiceUnavailable(MALFORMED, "the entry's account is not text")
    return MqttService(provider, host, port, ssl, username, password)


def mqtt_service(access: Access, *, timeout: float = TIMEOUT) -> MqttService:
    """Return the announced MQTT service, or raise :class:`ServiceUnavailable`."""
    if not access.ways:
        raise ServiceUnavailable(NO_SUPERVISOR)
    status, body = ask(access, "GET", SERVICE_PATH, timeout)
    if status in (401, 403):
        raise ServiceUnavailable(FORBIDDEN, f"HTTP {status}")
    if status == 400:
        # How the Supervisor says "Service not enabled": nobody provides it.
        raise ServiceUnavailable(NOT_ANNOUNCED)
    if status != 200:
        raise ServiceUnavailable(UNREACHABLE, f"HTTP {status}")
    if len(body) > MAX_RESPONSE_BYTES:
        raise ServiceUnavailable(MALFORMED, "the answer is too large to be a service entry")
    return _parse(_entry(body))


def installed_version(access: Access, *, timeout: float = TIMEOUT) -> tuple[int, ...]:
    """The Supervisor's own version, or :class:`ServiceUnavailable`.

    Every app may ask for it, without a permission in its manifest.
    """
    if not access.ways:
        raise ServiceUnavailable(NO_SUPERVISOR)
    status, body = ask(access, "GET", INFO_PATH, timeout)
    if status != 200:
        raise ServiceUnavailable(UNREACHABLE, f"HTTP {status}")
    found = _VERSION.match(str(_entry(body).get("supervisor")))
    if found is None:
        raise ServiceUnavailable(MALFORMED, "the answer names no version")
    return tuple(int(part) for part in found.groups())


class GroupsFromSupervisor:
    """Whether the groups that a request names are the Supervisor's own word.

    ``await names_groups()`` is true from Supervisor ``SUPERVISOR_WITH_GROUPS``
    on. That is asked for once. While the answer is no, or there is none, it is
    asked again after ``AGAIN`` seconds: the Supervisor updates itself while the
    app runs. ``version`` is called in a thread, and may block.
    """

    AGAIN = 15.0

    def __init__(
        self,
        version: Callable[[], tuple[int, ...]],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._version = version
        self._clock = clock
        self._lock = asyncio.Lock()
        self._known = False
        self._ask_from = float("-inf")
        self._said = ""

    async def __call__(self) -> bool:
        if self._known:
            return True
        async with self._lock:
            if not self._known and self._clock() >= self._ask_from:
                await self._ask()
                self._ask_from = self._clock() + self.AGAIN
            return self._known

    async def _ask(self) -> None:
        try:
            version = await asyncio.to_thread(self._version)
        except ServiceUnavailable as err:
            problem = f"its version could not be read ({err})"
        else:
            self._known = version >= _WITH_GROUPS
            problem = f"it is version {'.'.join(map(str, version))}"
        if not self._known and problem != self._said:
            self._said = problem
            log.warning(
                "pages for administrators stay closed: they need Supervisor %s or later, and %s",
                SUPERVISOR_WITH_GROUPS,
                problem,
            )


_WITH_GROUPS = tuple(int(part) for part in SUPERVISOR_WITH_GROUPS.split("."))


def offer_sidebar_entry(access: Access, done: Path, *, timeout: float = TIMEOUT) -> bool:
    """Switch this app's sidebar entry on, unless that was done before.

    ``done`` is an empty file that says it was. It is made before the request,
    and taken back only if the Supervisor was not reached or refused. Without
    it the app would ask again at the next start, and overrule an operator who
    has switched the entry off by then: so it does not ask when the file cannot
    be written, and does not ask twice when no answer came (the Supervisor can
    take longer than ``timeout``, and has done it all the same). Returns whether
    the entry was switched on now. Never raises: the app works the same
    without it.
    """
    if not access.ways:
        return False
    try:
        done.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        return False
    except OSError as err:
        log.warning("sidebar entry not switched on: cannot write %s (%s)", done, err.strerror)
        return False
    try:
        status, _ = ask(access, "POST", OWN_OPTIONS_PATH, timeout, {"ingress_panel": True})
        problem = "" if status == 200 else f"HTTP {status}"
    except NotAsked as err:
        problem = str(err)
    except ServiceUnavailable as err:
        log.info(
            "asked for an entry in Home Assistant's sidebar and got no answer (%s); if it is "
            'not there, switch on "Show in sidebar" on the app\'s page',
            err,
        )
        return False
    if problem:
        with contextlib.suppress(OSError):
            done.unlink(missing_ok=True)
        log.info("sidebar entry not switched on (%s); trying again at the next start", problem)
        return False
    log.info(
        "added this app to Home Assistant's sidebar; to take it out again, switch off "
        '"Show in sidebar" on the app\'s page'
    )
    return True


class _SocketConnection(http.client.HTTPConnection):
    """HTTP over the Supervisor's socket."""

    def __init__(self, way: Way, timeout: float) -> None:
        super().__init__(way.authority, timeout=timeout)
        self._path = way.socket

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def _connect(access: Access, timeout: float) -> tuple[http.client.HTTPConnection, Way]:
    """An open connection, over the first way that can be connected to."""
    failed = ""
    for way in access.ways:
        connection = (
            _SocketConnection(way, timeout)
            if way.socket
            else http.client.HTTPConnection(way.host, way.port, timeout=timeout)
        )
        try:
            connection.connect()
        except OSError as err:
            connection.close()
            failed = type(err).__name__
            continue
        access.took(way, failed)
        return connection, way
    raise NotAsked(UNREACHABLE, failed)


def ask(
    access: Access,
    method: str,
    path: str,
    timeout: float,
    body: dict | None = None,
    *,
    limit: int = MAX_RESPONSE_BYTES,
) -> tuple[int, bytes]:
    """One request to the Supervisor: the answer's status, and the start of its body."""
    connection, way = _connect(access, timeout)
    headers = {"Accept": "application/json"}
    if way.token:
        headers["Authorization"] = f"Bearer {way.token}"
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    try:
        connection.request(method, path, body=payload, headers=headers)
        response = connection.getresponse()
        try:
            return response.status, response.read(limit + 1)
        finally:
            # A capped read can stop short of the end, and an answer without
            # a length hands the socket to the response: close it here, not
            # whenever the object is collected.
            response.close()
    except (OSError, http.client.HTTPException) as err:
        # The error's class only: nothing from the exchange, which carried
        # the token.
        raise ServiceUnavailable(UNREACHABLE, type(err).__name__) from err
    finally:
        connection.close()
