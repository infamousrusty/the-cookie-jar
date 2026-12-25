"""The map's tile server: off unless the operator names one they trust.

A tile request tells the tile server which part of the world is being looked
at, at what zoom, and when: for a wardrive map, that is where the operator has
been. So the app fetches no tiles by default; the map draws its points on a
plain grid. An operator who runs a tile server (or chooses a provider) sets
``map_tile_url``; only then does the UI's Content-Security-Policy admit that
one origin for images, and only then does the browser fetch from it.

The template is checked strictly because it becomes both a CSP source and the
base of every tile URL:

* ``https``, or ``http`` to a literal private or loopback address (a tile
  server on the same host or local network). A name over plain HTTP could be
  answered by anyone on the path.
* exactly one each of ``{z}``, ``{x}`` and ``{y}``, where the UI substitutes
  whole numbers, and at most one ``{r}``, where it puts ``@2x`` on a
  high-density screen and nothing on another (the convention map libraries
  use for a tile of twice the detail). No other braces.
* no user name or password, no fragment, no white space or control
  characters, a host name of letters, digits, dots and hyphens.

A template that fails is not used, and the reason is shown on the map, rather
than stopping the app over a display setting.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

MAX_TEMPLATE_LENGTH = 512
MAX_ATTRIBUTION_LENGTH = 200

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")
_PLACEHOLDERS = ("{z}", "{x}", "{y}")
_DENSITY = "{r}"


class TileServerError(ValueError):
    """A tile template that is not used. ``code`` says why, for the UI."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class TileServer:
    template: str
    origin: str
    attribution: str


@dataclass(frozen=True, slots=True)
class MapSettings:
    """What the map may fetch. ``refused`` names why a configured server is not used."""

    tiles: TileServer | None = None
    refused: str | None = None


def _private_address(host: str) -> bool:
    if "%" in host:
        # The zone of an IPv6 address may be any text; no browser takes one in a URL.
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or (address.is_private and not address.is_link_local)


def parse_tile_server(template: object, attribution: object = "") -> TileServer:
    """Check a tile URL template; raise :class:`TileServerError` if it is not usable."""
    if not isinstance(template, str) or not 1 <= len(template) <= MAX_TEMPLATE_LENGTH:
        raise TileServerError("tile_url_length")
    if not template.isascii() or not template.isprintable() or any(c.isspace() for c in template):
        raise TileServerError("tile_url_characters")
    if any(template.count(mark) != 1 for mark in _PLACEHOLDERS) or template.count(_DENSITY) > 1:
        raise TileServerError("tile_url_placeholders")
    if "{" in re.split(r"[/?]", template.split("//", 1)[-1], maxsplit=1)[0]:
        # A placeholder in the host would make the CSP origin a guess.
        raise TileServerError("tile_url_placeholders")
    rest = template
    for mark in (*_PLACEHOLDERS, _DENSITY):
        rest = rest.replace(mark, "0")
    if "{" in rest or "}" in rest:
        raise TileServerError("tile_url_placeholders")
    try:
        parts = urlsplit(rest)
        port = parts.port
    except ValueError:
        raise TileServerError("tile_url_invalid") from None
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise TileServerError("tile_url_credentials")
    if parts.fragment or "#" in template:
        raise TileServerError("tile_url_fragment")
    host = parts.hostname or ""
    bracketed = parts.netloc.split("@")[-1].startswith("[")
    if not host or not (_HOST.fullmatch(host) or _private_address(host)):
        raise TileServerError("tile_url_host")
    if parts.scheme == "http":
        if not _private_address(host):
            raise TileServerError("tile_url_plain_http")
    elif parts.scheme != "https":
        raise TileServerError("tile_url_scheme")
    netloc = f"[{host}]" if bracketed else host
    if port is not None:
        netloc += f":{port}"
    if not isinstance(attribution, str):
        raise TileServerError("tile_attribution")
    attribution = attribution.strip()
    if len(attribution) > MAX_ATTRIBUTION_LENGTH or not attribution.isprintable():
        raise TileServerError("tile_attribution")
    return TileServer(
        template=template,
        origin=f"{parts.scheme}://{netloc}",
        attribution=attribution,
    )


def map_settings(template: object, attribution: object = "") -> MapSettings:
    """Settings from configuration: tiles off when no template, or one that is refused."""
    if template is None or template == "":
        return MapSettings()
    try:
        return MapSettings(tiles=parse_tile_server(template, attribution))
    except TileServerError as err:
        return MapSettings(refused=err.code)
