"""What this app asks of the Home Assistant Supervisor.

Two things: the MQTT service it announces (``mqtt_service``), and, once for
each installation, an entry for this app in Home Assistant's sidebar
(``offer_sidebar_entry``).

A broker app that provides MQTT on a Home Assistant host registers its
address and a shared account with the Supervisor; apps that declare the
``mqtt`` service in their manifest may read that entry. This module reads it,
once, and checks its shape. What the bridge then does with it, and what it
refuses, is decided in ``preflight.py``
(docs/architecture/decisions/0014-tiered-broker-connection-for-a-standard-install.md).

The Supervisor is reached at a fixed name over plain HTTP on the host's
internal network, which is how every app reaches it; the token it issued to
this container goes nowhere else. No proxy is used and no redirect followed:
this is a direct ``http.client`` connection, not a URL opener.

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
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .access import SUPERVISOR_WITH_GROUPS

log = logging.getLogger("biscuit_bridge.supervisor")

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


# Not running under the Supervisor at all: no token was issued.
NO_SUPERVISOR = "no_supervisor"
# The Supervisor answered: no app provides MQTT on this host.
NOT_ANNOUNCED = "not_announced"
# The Supervisor refused: the app's manifest does not declare the service.
FORBIDDEN = "forbidden"
# No answer, or an answer that is not a service entry.
UNREACHABLE = "unreachable"
MALFORMED = "malformed"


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


def mqtt_service(
    token: str | None,
    *,
    host: str = SUPERVISOR_HOST,
    port: int = SUPERVISOR_PORT,
    timeout: float = TIMEOUT,
) -> MqttService:
    """Return the announced MQTT service, or raise :class:`ServiceUnavailable`.

    ``token`` is the container's ``SUPERVISOR_TOKEN``. ``host`` and ``port``
    exist for the tests; the bridge always uses the defaults.
    """
    if not token:
        raise ServiceUnavailable(NO_SUPERVISOR)
    status, body = _exchange("GET", SERVICE_PATH, token, host, port, timeout)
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


def installed_version(
    token: str | None,
    *,
    host: str = SUPERVISOR_HOST,
    port: int = SUPERVISOR_PORT,
    timeout: float = TIMEOUT,
) -> tuple[int, ...]:
    """The Supervisor's own version, or :class:`ServiceUnavailable`.

    Every app may ask for it, without a permission in its manifest.
    """
    if not token:
        raise ServiceUnavailable(NO_SUPERVISOR)
    status, body = _exchange("GET", INFO_PATH, token, host, port, timeout)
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


def offer_sidebar_entry(
    token: str | None,
    done: Path,
    *,
    host: str = SUPERVISOR_HOST,
    port: int = SUPERVISOR_PORT,
    timeout: float = TIMEOUT,
) -> bool:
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
    if not token:
        return False
    try:
        done.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        return False
    except OSError as err:
        log.warning("sidebar entry not switched on: cannot write %s (%s)", done, err.strerror)
        return False
    try:
        status, _ = _exchange(
            "POST", OWN_OPTIONS_PATH, token, host, port, timeout, {"ingress_panel": True}
        )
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


def _exchange(
    method: str,
    path: str,
    token: str,
    host: str,
    port: int,
    timeout: float,
    body: dict | None = None,
) -> tuple[int, bytes]:
    """One request to the Supervisor: the answer's status, and the start of its body."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode()
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.connect()
    except OSError as err:
        connection.close()
        raise NotAsked(UNREACHABLE, type(err).__name__) from err
    try:
        connection.request(method, path, body=payload, headers=headers)
        response = connection.getresponse()
        try:
            return response.status, response.read(MAX_RESPONSE_BYTES + 1)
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
