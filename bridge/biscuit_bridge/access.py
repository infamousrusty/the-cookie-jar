"""Who may connect to the web UI.

The web UI has no authentication of its own. Under Home Assistant it does not
need one: ingress authenticates the user and is the only client, always from
the Supervisor's gateway address. That holds only if the UI refuses everyone
else, because the add-on's container is on a network shared with every other
add-on on the host. Home Assistant's add-on documentation states the rule: an
ingress server must accept connections from the gateway and nothing else.

This module is the pure part of that control: parsing the allow-list and
deciding whether a peer is on it. The listener applies it to every request
(``webui.py``). The peer is always the address of the TCP connection; request
headers such as ``X-Forwarded-For`` are never consulted, since any client can
set them.

It also holds a second, independent check on anything that changes state:
``write_refusal`` refuses a request that a page on another site could have
made the user's browser send.
"""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - typing only
    from asyncio import BaseTransport

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

# The Supervisor's address on the internal network. Every ingress request
# arrives from it (developers.home-assistant.io, "Presenting your app").
INGRESS_GATEWAY = "172.30.32.2"

_LOOPBACK: tuple[IpNetwork, ...] = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("::1/128"),
)


class AccessError(ValueError):
    """The web UI's listener settings are malformed or unsafe."""


def parse_peers(values: object) -> tuple[IpNetwork, ...]:
    """Validate ``webui.allowed_peers``: a list of addresses or CIDR ranges."""
    if not isinstance(values, list | tuple) or not all(isinstance(v, str) for v in values):
        raise AccessError("webui.allowed_peers must be a list of addresses or CIDR ranges")
    networks: list[IpNetwork] = []
    for value in values:
        try:
            network = ipaddress.ip_network(value.strip(), strict=False)
        except ValueError as err:
            raise AccessError(f"webui.allowed_peers: {value!r} is not an address or range") from err
        if network.prefixlen == 0:
            # An allow-list that admits everyone is not an allow-list, and it
            # would read as a control that is not there.
            raise AccessError(f"webui.allowed_peers: {value!r} would allow every address")
        networks.append(network)
    return tuple(networks)


def is_loopback_host(host: str) -> bool:
    """True when binding to ``host`` is reachable from this machine only."""
    if host.strip().lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host.strip())
    except ValueError:
        # Any other name could resolve to a routable interface.
        return False
    return any(address in network for network in _LOOPBACK)


def check_listener(host: str, allowed: tuple[IpNetwork, ...]) -> None:
    """Refuse a listener that anyone on the network could use.

    Off loopback, the operator has to say who may connect: Home Assistant's
    ingress gateway, a reverse proxy that authenticates, or an admin host.
    """
    if not is_loopback_host(host) and not allowed:
        raise AccessError(
            f"webui.host is {host!r}, which is reachable from the network, but "
            "webui.allowed_peers is empty. The web UI has no authentication of its "
            "own: list the addresses that may connect (an authenticating reverse "
            "proxy, an admin host), or bind to 127.0.0.1"
        )


def peer_address(transport: BaseTransport | None) -> str | None:
    """The address of the TCP connection. Never taken from request headers."""
    peername = transport.get_extra_info("peername") if transport is not None else None
    if isinstance(peername, tuple | list) and peername and isinstance(peername[0], str):
        return peername[0]
    return None


def peer_allowed(peer: str | None, allowed: tuple[IpNetwork, ...]) -> bool:
    """Whether the connection's peer address is on the allow-list.

    An empty list means no restriction beyond the bind address (which
    ``check_listener`` has limited to loopback). A peer whose address cannot
    be determined or parsed is refused.
    """
    if not allowed:
        return True
    if not peer:
        return False
    try:
        # An IPv6 peer may carry a zone ("fe80::1%eth0"); ipaddress accepts it
        # and ignores it when matching a network.
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        # A dual-stack socket reports an IPv4 client as ::ffff:a.b.c.d.
        address = address.ipv4_mapped
    return any(address in network for network in allowed)


# The header a state-changing request must carry, and the only value accepted.
# A page on another origin cannot add a custom header without a CORS preflight,
# and nothing here answers one.
WRITE_HEADER = "X-Cookie-Jar-Request"
WRITE_HEADER_VALUE = "1"
_SAFE_METHODS = frozenset({"GET", "HEAD"})


def write_refusal(method: str, marker: str | None, fetch_site: str | None) -> str | None:
    """Why a request must not change state, or ``None`` if it may.

    ``marker`` is the value of ``WRITE_HEADER`` and ``fetch_site`` that of
    ``Sec-Fetch-Site``. Ingress's session cookie already stops a cross-site
    request; this holds if that ever changes, and for any deployment behind
    another proxy.
    """
    if method.upper() in _SAFE_METHODS:
        return None
    if marker != WRITE_HEADER_VALUE:
        return "missing_request_header"
    # Sent by every current browser and not settable by page script. Where it
    # is absent (an old browser, a non-browser client) the header check stands.
    if fetch_site is not None and fetch_site != "same-origin":
        return "cross_site_request"
    return None


# Set by the Supervisor on every ingress request (supervisor/api/ingress.py,
# ``_init_header``): the Home Assistant user who is signed in, and that user's
# groups from ``SUPERVISOR_WITH_GROUPS`` on. Only from then on does the second
# one come from the Supervisor, so its version is asked for (``supervisor.py``).
REMOTE_USER_ID_HEADER = "X-Remote-User-Id"
REMOTE_USER_GROUPS_HEADER = "X-Remote-User-Groups"
# Home Assistant's administrators group (homeassistant.auth.const.GROUP_ID_ADMIN).
ADMIN_GROUP = "system-admin"
SUPERVISOR_WITH_GROUPS = "2026.10.4"
ADMIN_REQUIRED = "admin_required"
ROLE_UNKNOWN = "role_unknown"

_GATEWAY: tuple[IpNetwork, ...] = (ipaddress.ip_network(INGRESS_GATEWAY),)


def through_ingress(peer: str | None) -> bool:
    """Whether a connection from this address is Home Assistant's ingress."""
    return peer_allowed(peer or "", _GATEWAY)


def admin_refusal(groups: str | None, *, ingress: bool) -> str | None:
    """Why a request must not reach administrator-only routes, or ``None``.

    ``groups`` is the value of ``REMOTE_USER_GROUPS_HEADER``, ``None`` where it
    is missing or not the Supervisor's own, and ``ingress`` the answer of
    ``through_ingress``. Behind ingress the user has to be named as an
    administrator: without groups the role is not known, and that is a
    refusal of its own, because the way out of it is another. A bridge that
    runs by itself has no users: there the listener's address and its peer
    allow-list decide who may connect, and whoever may is let through.
    """
    if groups is None:
        return ROLE_UNKNOWN if ingress else None
    if ADMIN_GROUP in {group.strip() for group in groups.split(",")}:
        return None
    return ADMIN_REQUIRED
