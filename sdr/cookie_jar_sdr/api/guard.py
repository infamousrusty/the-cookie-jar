"""Who sent a request: the address, the key, and the page it came from."""

from __future__ import annotations

import ipaddress
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Final, NamedTuple

from aiohttp import web

from ..contracts import ContractError

#: ``__Host-`` makes the browser refuse the cookie unless it came over HTTPS (or
#: from the machine itself), for this host alone and for the whole of it.
COOKIE: Final = "__Host-sdr"
_BEARER: Final = "bearer "
#: What a key can look like. Anything else is none, and goes no further.
_KEY: Final = re.compile(r"cj[st]_[A-Za-z0-9_-]{43}")
_NODE_KEY: Final = re.compile(r"cjn_[A-Za-z0-9_-]{43}")


class Key(NamedTuple):
    """What a request shows to say who sent it."""

    secret: str | None
    #: A browser adds a cookie to a request without asking anyone.
    from_cookie: bool


def key_of(request: web.Request) -> Key:
    """The token in the header, or else the cookie."""
    header = request.headers.get("Authorization")
    if header is not None:
        if not header.lower().startswith(_BEARER):
            raise ContractError("not_signed_in", "only Bearer is known")
        token = header[len(_BEARER) :].strip()
        if not _KEY.fullmatch(token):
            raise ContractError("not_signed_in")
        return Key(token, from_cookie=False)
    cookie = request.cookies.get(COOKIE, "")
    return Key(cookie if _KEY.fullmatch(cookie) else None, from_cookie=True)


def node_key_of(request: web.Request) -> str:
    """The key of a remote machine, from the header alone."""
    header = request.headers.get("Authorization", "")
    token = header[len(_BEARER) :].strip() if header.lower().startswith(_BEARER) else ""
    if not _NODE_KEY.fullmatch(token):
        raise ContractError("not_signed_in")
    return token


def refuse_foreign(request: web.Request, *, behind_web: bool) -> None:
    """Refuse what a page of another site makes the browser send.

    ``Sec-Fetch-Site`` is set by the browser and no page can change it. Where it is
    missing, ``Origin`` must name this host, and the way to it: with HTTPS, a page that
    came without encryption is another site, and anybody in between could have made it.
    ``web`` says which way it was, and passes on nobody else's word for it. A request with
    neither did not come from a browser that can be trusted to send them, and is refused as
    well: a program uses a token, not a cookie.
    """
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        if site == "same-origin":
            return
    else:
        scheme = "http"
        if behind_web:
            scheme = request.headers.getall("X-Forwarded-Proto", [""])[-1]
        origin = request.headers.get("Origin", "")
        if origin.lower() == f"{scheme}://{request.host}".lower():
            return
    raise ContractError("foreign_request")


def refuse_foreign_name(request: web.Request) -> None:
    """Refuse a request that was sent to another name than this machine's.

    A page can let its own name point to 127.0.0.1. To the browser everything there
    then belongs to that page. Only used without ``web``, which knows its names.
    """
    host = request.host.lower()
    name = host.rpartition(":")[0] if re.search(r":[0-9]*\Z", host) else host
    try:
        if name == "localhost" or ipaddress.ip_address(name.strip("[]")).is_loopback:
            return
    except ValueError:
        pass
    raise ContractError("foreign_request", "the address is not one of this machine")


def address_of(request: web.Request, *, behind_web: bool) -> str:
    """The client's address.

    ``web`` appends the address that it saw to ``X-Forwarded-For``, so the last
    one is right, and what stands before it is the client's own claim.
    """
    if behind_web:
        last = request.headers.getall("X-Forwarded-For", [""])[-1].rsplit(",", 1)[-1].strip()
    else:
        last = request.remote or ""
    try:
        return str(ipaddress.ip_address(last))
    except ValueError:
        return ""


class Pace:
    """How many requests somebody may send: a burst, then a steady rate."""

    def __init__(
        self,
        *,
        burst: int = 60,
        per_second: float = 20.0,
        remembered: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._burst = float(burst)
        self._rate = per_second
        self._remembered = remembered
        self._clock = clock
        self._left: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def take(self, whose: str) -> None:
        """Count a request of this address or person, or refuse it."""
        moment = self._clock()
        left, since = self._left.get(whose, (self._burst, moment))
        left = min(self._burst, left + (moment - since) * self._rate)
        if left < 1:
            raise ContractError("too_many_requests", wait_s=1)
        self._left[whose] = (left - 1, moment)
        self._left.move_to_end(whose)
        if len(self._left) > self._remembered:
            self._left.popitem(last=False)
