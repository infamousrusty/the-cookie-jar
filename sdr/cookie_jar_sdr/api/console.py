"""The console: the files that a browser gets.

They are read once, at the start, by the names below. A request never becomes a path in a
file system, so there is none to escape from.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from aiohttp import web

from ..runtime import ConfigError

_PAGE: Final = "index.html"
_KINDS: Final = {
    ".css": "text/css",
    ".html": "text/html",
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
}
#: Files of the console itself, in ``sdr/console``.
OWN: Final = (
    *(_PAGE, "icon.svg", "sdr.css", "sdr.js"),
    *(
        "activity.js",
        "audio.js",
        "bands.js",
        "bookmarks.js",
        "catalogue.js",
        "controls.js",
        "decoders.js",
        "decoding.js",
        "desk.js",
        "errors.js",
        "files.js",
        "hardware.js",
        "legal.js",
        "live.js",
        "notes.js",
        "place.js",
        "profile.js",
        "radio.js",
    ),
    *(
        "ready.js",
        "receivers.js",
        "recording.js",
        "recordings.js",
        "scale.js",
        "scanner.js",
        "scanning.js",
        "server.js",
        "sound.js",
    ),
    *("spectrum.js", "stream.js", "surface.js", "waterfall.js"),
)
#: What it has in common with the app. They come from there, so there is one of each.
SHARED: Final = ("app.css", "ui.js")

#: Scripts and styles come from here and from nowhere else, no text becomes a script or
#: markup (Trusted Types without a policy), and no other page can show this one in a frame.
_HEADERS: Final = {
    "Cache-Control": "no-cache",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; media-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'; "
        "require-trusted-types-for 'script'; trusted-types 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(), serial=(), usb=()",
}


class Console:
    """The files, ready to be sent."""

    def __init__(self, folders: tuple[Path, ...]) -> None:
        self._files: dict[str, tuple[bytes, str, str]] = {}
        for name in (*OWN, *SHARED):
            path = "/" if name == _PAGE else f"/assets/{name}"
            raw = _read(name, folders)
            mark = hashlib.sha256(raw).hexdigest()[:32]
            self._files[path] = (raw, _KINDS[Path(name).suffix], mark)

    @classmethod
    def configured(cls, environment: Mapping[str, str]) -> Console | None:
        """The console from the folders in ``SDR_CONSOLE``, or none."""
        text = environment.get("SDR_CONSOLE", "")
        return cls(tuple(map(Path, text.split(os.pathsep)))) if text else None

    @property
    def paths(self) -> tuple[str, ...]:
        """Everything that can be asked for."""
        return tuple(self._files)

    async def answer(self, request: web.Request) -> web.Response:
        """One file, or that the browser has it already."""
        raw, kind, mark = self._files[request.path]
        known = any(tag.value == mark for tag in request.if_none_match or ())
        response = (
            web.Response(status=304)
            if known
            else web.Response(body=raw, content_type=kind, charset="utf-8")
        )
        response.headers.update(_HEADERS)
        response.etag = mark
        return response


def _read(name: str, folders: tuple[Path, ...]) -> bytes:
    for folder in folders:
        try:
            return (folder / name).read_bytes()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise ConfigError(f"{name} of the console cannot be read: {exc.strerror}") from None
    raise ConfigError(f"no folder in SDR_CONSOLE has {name}")
