"""Biscuits that Home Assistant reaches through its Bluetooth proxies (ADR-0016).

A Biscuit behind an ESPHome Bluetooth proxy is connected to Home Assistant
Core, through the ``biscuit_recon`` integration, not to this app. The app
reaches those Biscuits through WebSocket commands the integration registers,
over the Supervisor's proxy to Core (``WS_URL``), authenticated with the token
the Supervisor issued to this container (``SUPERVISOR_TOKEN``, granted by
``homeassistant_api: true`` in the app's manifest).

This module is deliberately narrow, in the same way as ``receiver_admin``:

* it sends the integration's own commands only (list, run, what a Biscuit has
  heard (ADR-0028), and the capture commands of ADR-0027), rebuilt from
  validated fields; nothing a browser sends is forwarded;
* a command names a catalogue ``key`` with optional ``args`` and ``confirm``,
  the same surface as the ``biscuit_recon.run_command`` action, so the app can
  drive a Biscuit as fully as the integration can. The integration runs it
  through its own gated path: an attack still needs the terms acceptance, the
  master switch and a confirm that echoes the key (ADR-0005/0011/0016), and
  this app is a second admin surface, not a weaker one;
* every answer is projected through an allow-list of fields and types, so a
  field added to the integration does not reach a browser by accident;
* error codes are mapped from known lists; a refusal carries only the shared
  core's own snake_case token, never exception text;
* the token is sent once per connection, in the authentication message, and
  is never logged.

One connection is held, opened on first use and dropped on any failure, so
the next request opens a fresh one. Requests are sent one at a time.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any

import aiohttp

log = logging.getLogger("biscuit_bridge.ha_devices")

# Plain WebSocket by necessity: the Supervisor serves its API, and this proxy,
# only over plain HTTP on the host's internal network, which every app uses
# (supervisor.py reaches it the same way). There is no TLS endpoint to use,
# so the Semgrep insecure-WebSocket rule is suppressed on this line only.
WS_URL = "ws://supervisor/core/websocket"  # nosemgrep
SUPERVISOR_ENV = "SUPERVISOR_TOKEN"

_TIMEOUT_SECONDS = 10.0
_MAX_MESSAGE_BYTES = 256 * 1024
_MAX_DEVICES = 64
_MAX_TEXT = 64
_MAX_SECONDS = 10.0**9
# Bounds on what the app may send. The shared core validates the key, the args
# and the confirm again and is the authority; these only keep an oversize or
# malformed message off the wire. A command goes to a Biscuit as one Bluetooth
# write, which carries about 512 bytes: 480 characters is roughly what is left
# for its arguments beside its name.
_MAX_KEY = 64
MAX_ARGS = 480
_MAX_CONFIRM = 64
# A catalogue key is lower-case snake/alnum (e.g. ``atk_bt_airtag``).
_KEY = re.compile(rf"[a-z0-9_]{{1,{_MAX_KEY}}}")

# Home Assistant device ids are 32 lower-case hex digits.
_DEVICE_ID = re.compile(r"[0-9a-f]{32}")
_ADDRESS = re.compile(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}|[0-9A-Fa-f-]{32,40}")
_PATHS = frozenset({"proxy", "local", "unknown"})
_CLOSED = frozenset(
    {
        aiohttp.WSMsgType.CLOSE,
        aiohttp.WSMsgType.CLOSED,
        aiohttp.WSMsgType.CLOSING,
        aiohttp.WSMsgType.ERROR,
    }
)

# Errors, as codes the interface knows how to say.
UNAVAILABLE = "ha_unavailable"  # no connection, no answer, or not under a Supervisor
UNAUTHORIZED = "ha_unauthorized"  # the token or the user was refused
INTEGRATION_MISSING = "integration_missing"  # biscuit_recon is not installed/loaded
INTEGRATION_OUTDATED = "integration_outdated"  # it is, but does not know this command yet
DEVICE_NOT_FOUND = "ha_device_not_found"
BISCUIT_UNREACHABLE = "biscuit_unreachable"
COMMAND_REFUSED = "command_refused"
BAD_RESPONSE = "ha_bad_response"
BAD_REQUEST = "bad_request"
CAPTURE_BUSY = "capture_busy"  # the Biscuit already has a capture window open

# Raw lines asked for at a time. A line is at most 2 KiB, and JSON may escape
# each byte to six, so a page this long always fits in _MAX_MESSAGE_BYTES.
CAPTURE_PAGE = 20
_MAX_LINE = 2048
_DIRECTIONS = frozenset({"rx", "tx"})
_CAPTURE_ENDINGS = frozenset({"stopped", "time_limit", "cap_reached"})

# Devices asked for at a time. An entry is at most about 700 bytes of JSON.
HEARD_LIMIT = 300
_MAX_DETAIL = 32
_KINDS = frozenset({"bt", "ap", "sta"})
_REF = re.compile(r"[0-9a-f]{16}")

# The integration's refusal reason is the shared core's own token, always a
# short snake_case string (``terms_not_accepted``, ``attack_requires_confirm``,
# ``unknown_key`` …) generated from fixed literals, never user data. Pass one on
# when it has that shape, so the app can word every refusal without this module
# tracking the core's whole list.
_SAFE_REASON = re.compile(r"[a-z_]{1,48}")


class HaDevicesError(Exception):
    """A request failed. ``code`` is one of the constants above."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(f"{code}: {reason}" if reason else code)
        self.code = code
        self.reason = reason


@dataclass(frozen=True, slots=True)
class CapturePage:
    """Some raw lines of a capture: ``(milliseconds, direction, line)`` each.

    Personal data. The capture service redacts them as they arrive.
    """

    items: tuple[tuple[int, str, str], ...]
    next: int  # the cursor to ask from next
    finished: bool  # the window is closed and nothing lies past ``next``
    ended: str  # why it closed, or "" while open or when the window is gone


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    # Printable only: the value is shown as text, and also logged nowhere.
    return "".join(ch for ch in value if ch.isprintable())[:_MAX_TEXT]


def _count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _is_seconds(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return 0 <= value < _MAX_SECONDS


def _device(raw: object) -> dict[str, Any] | None:
    """One device, reduced to known fields of known types, or ``None``."""
    if not isinstance(raw, dict):
        return None
    device_id = raw.get("device_id")
    if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
        return None
    address = raw.get("address")
    since = raw.get("seconds_since_seen")
    if not _is_seconds(since):
        since = None
    counts = raw.get("counts")
    if not isinstance(counts, dict):
        counts = {}
    path = raw.get("connection_path")
    return {
        "device_id": device_id,
        "name": _text(raw.get("name")) or "Biscuit",
        "address": address if isinstance(address, str) and _ADDRESS.fullmatch(address) else "",
        "firmware": _text(raw.get("firmware")),
        "connected": raw.get("connected") is True,
        "available": raw.get("available") is True,
        "connection_path": path if isinstance(path, str) and path in _PATHS else "unknown",
        "proxy": _text(raw.get("proxy")),
        "reachability": _text(raw.get("reachability")),
        "seconds_since_seen": since,
        "scan_state": _text(raw.get("scan_state")) or "idle",
        "counts": {kind: _count(counts.get(kind)) for kind in ("bt", "ap", "sta")},
        # Whether this Biscuit's attack master switch is on. The app offers the
        # attack controls only then; the terms acceptance and the per-command
        # confirm are enforced by the integration when one is pressed.
        "attacks_enabled": raw.get("attacks_enabled") is True,
    }


def _whole(value: object, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def _heard_item(raw: object) -> dict[str, Any] | None:
    """One heard device, reduced to known fields of known types, or ``None``."""
    if not isinstance(raw, dict):
        return None
    ref, kind = raw.get("ref"), raw.get("kind")
    first, last = raw.get("first_age"), raw.get("last_age")
    if not isinstance(ref, str) or not _REF.fullmatch(ref):
        return None
    if not isinstance(kind, str) or kind not in _KINDS:
        return None
    if not _is_seconds(first) or not _is_seconds(last):
        return None
    return {
        "ref": ref,
        "kind": kind,
        "id": _text(raw.get("id")),
        "name": _text(raw.get("name")),
        "detail": _text(raw.get("detail"))[:_MAX_DETAIL],
        "channel": _whole(raw.get("channel"), 0, 999),
        "band": _text(raw.get("band"))[:_MAX_DETAIL],
        "network": _text(raw.get("network"))[:_MAX_DETAIL],
        "rssi": _whole(raw.get("rssi"), -200, 50),
        "best": _whole(raw.get("best"), -200, 50),
        "seen": _count(raw.get("seen")),
        "first_age": first,
        "last_age": last,
    }


def _heard(raw: object) -> dict[str, Any]:
    """What a Biscuit has heard, checked field by field."""
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        raise HaDevicesError(BAD_RESPONSE)
    items = [i for i in map(_heard_item, raw["items"][:HEARD_LIMIT]) if i is not None]
    return {
        "items": items,
        "total": max(_count(raw.get("total")), len(items)),
        "crowded_out": _count(raw.get("crowded_out")),
        "keep_seconds": _count(raw.get("keep_seconds")),
        "connected": raw.get("connected") is True,
        "scan_state": _text(raw.get("scan_state")) or "idle",
        "problem": _text(raw.get("problem")),
    }


def _error(error: object) -> HaDevicesError:
    """Map an error answer from Home Assistant to one of this module's codes."""
    code = error.get("code") if isinstance(error, dict) else None
    reason = error.get("message") if isinstance(error, dict) else None
    if code == "unknown_command":
        return HaDevicesError(INTEGRATION_MISSING)
    if code == "unauthorized":
        return HaDevicesError(UNAUTHORIZED)
    if code == "not_found":
        return HaDevicesError(DEVICE_NOT_FOUND)
    if code == "unreachable":
        return HaDevicesError(BISCUIT_UNREACHABLE)
    if code == "command_refused":
        text = reason if isinstance(reason, str) and _SAFE_REASON.fullmatch(reason) else ""
        return HaDevicesError(COMMAND_REFUSED, text)
    if code == "already_running":
        return HaDevicesError(CAPTURE_BUSY)
    if code == "invalid_format":
        # The app built the message; an integration older or newer than this
        # app may not take every field.
        return HaDevicesError(COMMAND_REFUSED)
    return HaDevicesError(BAD_RESPONSE)


def validate_command(
    device_id: object, key: object, args: object, confirm: object
) -> dict[str, str]:
    """The fields of one command message, or ``HaDevicesError(BAD_REQUEST)``.

    The shape only: a valid device id, a key that looks like a catalogue key,
    and bounded ``args`` / ``confirm`` strings. Whether the key exists, whether
    the args are right for it and whether an attack is authorised are the
    integration's to decide; it is the authority.
    """
    if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
        raise HaDevicesError(BAD_REQUEST, "device_id")
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise HaDevicesError(BAD_REQUEST, "key")
    args = "" if args is None else args
    confirm = "" if confirm is None else confirm
    if not isinstance(args, str) or len(args) > MAX_ARGS:
        raise HaDevicesError(BAD_REQUEST, "args")
    if not isinstance(confirm, str) or len(confirm) > _MAX_CONFIRM:
        raise HaDevicesError(BAD_REQUEST, "confirm")
    return {"device_id": device_id, "key": key, "args": args, "confirm": confirm}


def _capture_page(raw: object, since: int) -> CapturePage:
    """A fetch answer, checked field by field."""
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        raise HaDevicesError(BAD_RESPONSE)
    items = []
    for item in raw["items"][:CAPTURE_PAGE]:
        if not isinstance(item, dict):
            raise HaDevicesError(BAD_RESPONSE)
        direction, line = item.get("dir"), item.get("line")
        if direction not in _DIRECTIONS or not isinstance(line, str):
            raise HaDevicesError(BAD_RESPONSE)
        items.append((_count(item.get("ms")), str(direction), line[:_MAX_LINE]))
    cursor = _count(raw.get("next"))
    if items and cursor <= since:
        raise HaDevicesError(BAD_RESPONSE)  # would ask for the same page for ever
    ended = raw.get("reason")
    return CapturePage(
        items=tuple(items),
        next=cursor if items else since,
        finished=raw.get("done") is True and raw.get("running") is not True,
        ended=ended if ended in _CAPTURE_ENDINGS else "",
    )


class HaDevices:
    """Client for the ``biscuit_recon`` WebSocket commands."""

    def __init__(self, token: str, url: str = WS_URL, *, timeout: float = _TIMEOUT_SECONDS):
        if not token:
            raise ValueError("a Supervisor token is required")
        self._token = token
        self._url = url
        self._timeout = timeout
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()

    @classmethod
    def from_environment(cls) -> HaDevices | None:
        """A client when running under the Supervisor, else ``None``."""
        token = os.environ.get(SUPERVISOR_ENV, "")
        return cls(token) if token else None

    def __repr__(self) -> str:  # never show the token
        return f"HaDevices(url={self._url!r})"

    async def devices(self) -> list[dict[str, Any]]:
        result = await self._request({"type": "biscuit_recon/devices"})
        raw = result.get("devices") if isinstance(result, dict) else None
        if not isinstance(raw, list):
            raise HaDevicesError(BAD_RESPONSE)
        devices = [d for d in (_device(item) for item in raw[:_MAX_DEVICES]) if d is not None]
        return sorted(devices, key=lambda d: (d["name"].lower(), d["device_id"]))

    async def command(
        self, device_id: object, key: object, *, args: object = "", confirm: object = ""
    ) -> str:
        fields = validate_command(device_id, key, args, confirm)
        result = await self._request({"type": "biscuit_recon/command", **fields})
        if not isinstance(result, dict) or result.get("sent") != fields["key"]:
            raise HaDevicesError(BAD_RESPONSE)
        return fields["key"]

    async def heard(self, device_id: object) -> dict[str, Any]:
        """What this Biscuit has heard lately, newest first."""
        return _heard(await self._observations("", device_id, limit=HEARD_LIMIT))

    async def heard_clear(self, device_id: object) -> None:
        """Have the integration empty that list."""
        await self._observations("/clear", device_id)

    async def _observations(self, verb: str, device_id: object, **fields: int) -> object:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise HaDevicesError(BAD_REQUEST, "device_id")
        try:
            return await self._request(
                {"type": f"biscuit_recon/observations{verb}", "device_id": device_id, **fields}
            )
        except HaDevicesError as err:
            if err.code == INTEGRATION_MISSING:
                # It gave out this device id, so it is there: an older version.
                raise HaDevicesError(INTEGRATION_OUTDATED) from None
            raise

    async def capture_start(self, device_id: object, *, seconds: int, lines: int) -> None:
        """Open a window on the Biscuit's raw lines; the integration limits it again."""
        await self._capture("start", device_id, seconds=seconds, lines=lines)

    async def capture_fetch(self, device_id: object, since: int) -> CapturePage:
        answer = await self._capture("fetch", device_id, since=since, limit=CAPTURE_PAGE)
        return _capture_page(answer, since)

    async def capture_stop(self, device_id: object) -> None:
        await self._capture("stop", device_id)

    async def capture_clear(self, device_id: object) -> None:
        """Have the integration drop the raw lines it holds."""
        await self._capture("clear", device_id)

    async def _capture(self, verb: str, device_id: object, **fields: int) -> object:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise HaDevicesError(BAD_REQUEST, "device_id")
        return await self._request(
            {"type": f"biscuit_recon/capture/{verb}", "device_id": device_id, **fields}
        )

    async def close(self) -> None:
        async with self._lock:
            await self._drop()

    # -- connection ---------------------------------------------------------

    async def _request(self, message: dict[str, Any]) -> object:
        async with self._lock:
            try:
                async with asyncio.timeout(self._timeout):
                    ws = await self._connection()
                    msg_id = next(self._ids)
                    await ws.send_str(json.dumps({"id": msg_id, **message}))
                    while True:
                        answer = await self._receive(ws)
                        if answer.get("id") != msg_id:
                            continue  # nothing else is subscribed; skip strays
                        break
            except HaDevicesError as err:
                if err.code in (UNAVAILABLE, UNAUTHORIZED, BAD_RESPONSE):
                    await self._drop()
                raise
            except (TimeoutError, aiohttp.ClientError, OSError) as exc:
                await self._drop()
                log.warning("Home Assistant did not answer: %s", type(exc).__name__)
                raise HaDevicesError(UNAVAILABLE) from None
        if answer.get("type") != "result":
            raise HaDevicesError(BAD_RESPONSE)
        if answer.get("success") is True:
            return answer.get("result")
        raise _error(answer.get("error"))

    async def _connection(self) -> aiohttp.ClientWebSocketResponse:
        if self._ws is not None and not self._ws.closed:
            return self._ws
        await self._drop()
        self._session = aiohttp.ClientSession()
        self._ws = await self._session.ws_connect(
            self._url, max_msg_size=_MAX_MESSAGE_BYTES, autoping=True, heartbeat=30
        )
        hello = await self._receive(self._ws)
        if hello.get("type") != "auth_required":
            raise HaDevicesError(BAD_RESPONSE)
        await self._ws.send_str(json.dumps({"type": "auth", "access_token": self._token}))
        verdict = await self._receive(self._ws)
        if verdict.get("type") == "auth_invalid":
            log.warning("Home Assistant refused this app's token")
            raise HaDevicesError(UNAUTHORIZED)
        if verdict.get("type") != "auth_ok":
            raise HaDevicesError(BAD_RESPONSE)
        log.info("connected to Home Assistant for proxied Biscuits")
        return self._ws

    async def _receive(self, ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
        msg = await ws.receive()
        if msg.type in _CLOSED:
            raise HaDevicesError(UNAVAILABLE)
        if msg.type is not aiohttp.WSMsgType.TEXT:
            raise HaDevicesError(BAD_RESPONSE)
        try:
            data = json.loads(msg.data)
        except ValueError:
            raise HaDevicesError(BAD_RESPONSE) from None
        if not isinstance(data, dict):
            raise HaDevicesError(BAD_RESPONSE)
        return data

    async def _drop(self) -> None:
        ws, session = self._ws, self._session
        self._ws = self._session = None
        if ws is not None and not ws.closed:
            await ws.close()
        if session is not None and not session.closed:
            await session.close()
