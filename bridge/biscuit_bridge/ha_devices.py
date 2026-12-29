"""Biscuits that Home Assistant reaches through its Bluetooth proxies (ADR-0016).

A Biscuit behind an ESPHome Bluetooth proxy is connected to Home Assistant
Core, through the ``the_cookie_jar`` integration, not to this app. The app
reaches those Biscuits through WebSocket commands the integration registers,
over the Supervisor's proxy to Core (``WS_PATH``, granted by ``homeassistant_api:
true`` in the app's manifest). ``supervisor.py`` knows the ways to the Supervisor:
over its socket, which tells it by itself who is asking, or over the host's internal
network, authenticated with the token that it issued to this container.

This module is deliberately narrow, in the same way as ``receiver_admin``:

* it sends the integration's own commands (list, run, what a Biscuit has
  heard (ADR-0028), and the capture commands of ADR-0027), rebuilt from
  validated fields, and four fixed ones of Home Assistant's, for setting the
  integration up (ADR-0034): which version of it is loaded, how many Biscuits are
  set up in it, a notification, and the restart; nothing a browser sends is
  forwarded;
* a command names a catalogue ``key`` with optional ``args`` and ``confirm``,
  the same surface as the ``the_cookie_jar.run_command`` action, so the app can
  drive a Biscuit as fully as the integration can. The integration runs it
  through its own gated path: an attack still needs the terms acceptance, the
  master switch and a confirm that echoes the key (ADR-0005/0011/0016), and
  this app is a second admin surface, not a weaker one;
* every answer is projected through an allow-list of fields and types, so a
  field added to the integration does not reach a browser by accident;
* error codes are mapped from known lists; a refusal carries only the shared
  core's own snake_case token, never exception text;
* the token is sent once per connection over the network, in the authentication
  message, never over the socket, and is never logged.

One connection is held, opened on first use and dropped when it fails, so
the next request opens a fresh one. Requests run side by side and their answers
are told apart by number: a command to a Biscuit that Home Assistant is still
trying to reach holds up no Stop, for that one or another. Except for a Biscuit that
the integration has under its earlier name, which does not keep to the order that it
is given (``in_order``). A command has more time than a question, and when no answer
comes it is said that it may have been carried out (``OUTCOME_UNKNOWN``).

The app may meet the integration in another version than its own: each says which
version of these commands it speaks (``handshake.py``), and one that does not go
together with this app is not used. It may also meet it under its earlier name,
``biscuit_recon`` (ADR-0034), whose commands are the same and which says nothing
about versions.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from . import __version__, handshake
from .catalogue import INDEX, STOP_COMMANDS
from .health import read_health
from .heard import FINDS, MAX_ASKS, PLACES
from .scan_state import IDLE, NOTHING_TOLD
from .scans import TOPIC_IDS
from .sighting import FOUND, KINDS
from .supervisor import Access, Way

log = logging.getLogger("biscuit_bridge.ha_devices")

WS_PATH = "/core/websocket"
FLOW_PATH = "/core/api/config/config_entries/flow"
# What the integration's set-up form takes for "no Biscuit, only other boards"
# (``config_flow.py`` there).
_ONLY_BOARDS = "boards"

_TIMEOUT_SECONDS = 10.0
# The integration may have to connect to the Biscuit before it can send it a command.
# Through a Bluetooth proxy that can take 20 seconds, and well over a minute to be
# given up.
_COMMAND_SECONDS = 30.0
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
_FLOW = re.compile(r"[0-9A-Za-z]{16,64}")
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

# The integration's domain, which its commands start with, and its earlier one.
INTEGRATION = "the_cookie_jar"
LEGACY_INTEGRATION = "biscuit_recon"

# Errors, as codes the interface knows how to say.
UNAVAILABLE = "ha_unavailable"  # no connection, no answer, or not under a Supervisor
UNAUTHORIZED = "ha_unauthorized"  # the token or the user was refused
INTEGRATION_MISSING = "integration_missing"  # the_cookie_jar is not installed/loaded
INTEGRATION_OUTDATED = "integration_outdated"  # it is, and is too old for this app or command
APP_OUTDATED = "app_outdated"  # it is, and no longer works with an app as old as this one
DEVICE_NOT_FOUND = "ha_device_not_found"
BISCUIT_UNREACHABLE = "biscuit_unreachable"
COMMAND_REFUSED = "command_refused"
BAD_RESPONSE = "ha_bad_response"
BAD_REQUEST = "bad_request"
CAPTURE_BUSY = "capture_busy"  # the Biscuit already has a capture window open
RESTART_REFUSED = "restart_refused"  # Home Assistant found a reason not to restart
# Home Assistant was given a command, and did not say what became of it. It may still
# carry it out: that is not known to have failed.
OUTCOME_UNKNOWN = "outcome_unknown"
# A command was held back, because the operator pressed Stop after asking for it.
STOPPED_MEANWHILE = "stopped_meanwhile"

# Asked at the moment that a command is to be sent: "", or the code for why it no longer is.
type Objection = Callable[[], str]

# A restart is preceded by a check of Home Assistant's whole configuration.
_RESTART_SECONDS = 60.0

# Raw lines asked for at a time. A line is at most 2 KiB, and JSON may escape
# each byte to six, so a page this long always fits in _MAX_MESSAGE_BYTES.
CAPTURE_PAGE = 20
_MAX_LINE = 2048
_DIRECTIONS = frozenset({"rx", "tx"})
_CAPTURE_ENDINGS = frozenset({"stopped", "time_limit", "cap_reached"})

# Devices asked for at a time. An entry is at most about 800 bytes of JSON.
HEARD_LIMIT = 300
_MAX_DETAIL = 64
_MAX_NETWORK = 32
_REF = re.compile(r"[0-9a-f]{16}")
_FRAME_KINDS = ("beacons", "probes", "deauths", "data", "eapol")
# What an integration that does not say so can listen for and show: those
# before 1.0.0-alpha.10 knew these scans, and dropped the results of the others.
_TOPICS_BEFORE = frozenset(
    {"networks", "clients", "bluetooth", "airtag", "flipper", "skimmer", "axon", "meshtastic"}
)
# Those also take these for ordinary scans. They send deauthentication frames.
_ATTACKS_SINCE = frozenset({"sniff_pmkid_d", "sniff_pmkid_dl"})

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


def _topics(value: object) -> list[str]:
    """What this Biscuit can be asked to listen for, as its integration says."""
    if value is None:
        return sorted(_TOPICS_BEFORE)
    if not isinstance(value, list):
        return []
    return sorted(TOPIC_IDS.intersection(t for t in value if isinstance(t, str)))


def _known_topic(value: object) -> str:
    return value if isinstance(value, str) and value in TOPIC_IDS else ""


def _scan_details(raw: dict[str, Any]) -> dict[str, Any]:
    """What the integration says of the Biscuit's scan, beside its name.

    ``scan_told`` is ``ScanState.told``. An integration from before that is taken
    at its word about a scan that runs. It says "idle" after a Stop, and also when
    it has just connected or been loaded: whether somebody stopped the Biscuit is
    then not known, any more than after a restart.
    """
    told = raw.get("scan_told")
    if not isinstance(told, str):
        runs = raw.get("scan_state") if raw.get("connected") is True else IDLE
        told = NOTHING_TOLD if runs in (None, "", IDLE) else runs
    return {
        "scan_known": raw.get("scan_known") is not False and bool(_text(raw.get("scan_state"))),
        "scan_told": _text(told),
        "problem": _text(raw.get("problem")),
    }


def _health(value: object) -> dict[str, str]:
    """What the Biscuit says about itself, by the same rules as over the app's own link."""
    if not isinstance(value, dict):
        return {}
    return read_health(json.dumps(value).encode("utf-8"))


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
    scan = _scan_details(raw)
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
        # For how long Home Assistant leaves it to whoever wants it (ADR-0038).
        "released_for": _count(raw.get("released_for")),
        # Released and not back yet; an integration from before that knows the time only.
        "pending": raw.get("pending") is True or _count(raw.get("released_for")) > 0,
        "health": _health(raw.get("health")),
        # "" when that is not known, which is not idle.
        "scan_state": _text(raw.get("scan_state")) if scan["scan_known"] else "",
        **scan,
        "counts": {kind: _count(counts.get(kind)) for kind in ("bt", "ap", "sta")},
        # Whether this Biscuit's attack master switch is on. The app offers the
        # attack controls only then; the terms acceptance and the per-command
        # confirm are enforced by the integration when one is pressed.
        "attacks_enabled": raw.get("attacks_enabled") is True,
        "topics": _topics(raw.get("topics")),
    }


def _whole(value: object, low: int, high: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return None
    return value


def _asks(value: object) -> list[str]:
    names = value[:MAX_ASKS] if isinstance(value, list) else []
    return [name for name in (_text(n)[:_MAX_NETWORK] for n in names) if name]


def _frames(raw: object) -> dict[str, Any] | None:
    """The Biscuit's own frame counts, or ``None`` when it is not counting."""
    if not isinstance(raw, dict) or not _is_seconds(raw.get("age")):
        return None
    return {
        **{kind: _count(raw.get(kind)) for kind in _FRAME_KINDS},
        "weakest": _whole(raw.get("weakest"), -200, 50),
        "strongest": _whole(raw.get("strongest"), -200, 50),
        "age": raw["age"],
    }


def _heard_item(raw: object) -> dict[str, Any] | None:
    """One heard device, reduced to known fields of known types, or ``None``."""
    if not isinstance(raw, dict):
        return None
    ref, kind = raw.get("ref"), raw.get("kind")
    first, last = raw.get("first_age"), raw.get("last_age")
    if not isinstance(ref, str) or not _REF.fullmatch(ref):
        return None
    if not isinstance(kind, str) or kind not in KINDS:
        return None
    what = _text(raw.get("what")) if kind == FOUND else ""
    if kind == FOUND and what not in FINDS:
        return None
    if not _is_seconds(first) or not _is_seconds(last):
        return None
    return {
        "ref": ref,
        "kind": kind,
        "what": what,
        "id": _text(raw.get("id")),
        "name": _text(raw.get("name")),
        "detail": _text(raw.get("detail"))[:_MAX_DETAIL],
        "channel": _whole(raw.get("channel"), 0, 999),
        "band": _text(raw.get("band"))[:_MAX_NETWORK],
        "network": _text(raw.get("network"))[:_MAX_NETWORK],
        "asks": _asks(raw.get("asks")),
        "found_by": _known_topic(raw.get("found_by")),
        "burst": _count(raw.get("burst")),
        "burst_age": raw.get("burst_age") if _is_seconds(raw.get("burst_age")) else None,
        "rssi": _whole(raw.get("rssi"), -200, 50),
        "best": _whole(raw.get("best"), -200, 50),
        "seen": _count(raw.get("seen")),
        "first_age": first,
        "last_age": last,
    }


def _full(raw: dict[str, Any]) -> list[str]:
    """Which places of the list had to make room."""
    full = raw.get("full")
    if isinstance(full, list):
        return [place for place in PLACES if place in full]
    # An integration from before the places counts what one list lost.
    return [PLACES[0]] if _count(raw.get("crowded_out")) else []


def _heard(raw: object) -> dict[str, Any]:
    """What a Biscuit has heard, checked field by field."""
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
        raise HaDevicesError(BAD_RESPONSE)
    items = [i for i in map(_heard_item, raw["items"][:HEARD_LIMIT]) if i is not None]
    return {
        "items": items,
        "total": max(_count(raw.get("total")), len(items)),
        "full": _full(raw),
        "keep_seconds": _count(raw.get("keep_seconds")),
        "frames": _frames(raw.get("frames")),
        "connected": raw.get("connected") is True,
        "scan_state": _text(raw.get("scan_state")),
        **_scan_details(raw),
    }


def _error(error: object, message_type: object = "") -> HaDevicesError:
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
    if code == "home_assistant_error" and message_type == "call_service":
        # The restart: it checks the configuration first, and does not go ahead
        # when that has an error or while the database is being upgraded.
        return HaDevicesError(RESTART_REFUSED)
    if code == "invalid_format":
        # The app built the message; an integration older or newer than this
        # app may not take every field.
        return HaDevicesError(COMMAND_REFUSED)
    return HaDevicesError(BAD_RESPONSE)


def _result(answer: dict[str, Any], message_type: object) -> object:
    """What Home Assistant answered, or the ``HaDevicesError`` it stands for."""
    if answer.get("type") != "result":
        raise HaDevicesError(BAD_RESPONSE)
    if answer.get("success") is True:
        return answer.get("result")
    raise _error(answer.get("error"), message_type)


def _refuse_misfit(fit: str | None) -> None:
    if fit in handshake.APART:
        raise HaDevicesError(INTEGRATION_OUTDATED if fit == handshake.OLDER else APP_OUTDATED)


def _stops(command: str, key: object) -> bool:
    """Whether this ends something: a scan, an attack, a capture, the keeping of data."""
    if command == "command":
        spec = INDEX.get(str(key))
        return spec is not None and spec.command in STOP_COMMANDS
    return command.endswith(("/stop", "/clear"))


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


async def _over_a_way[T](
    access: Access, use: Callable[[aiohttp.ClientSession, Way], Awaitable[T]]
) -> tuple[aiohttp.ClientSession, T]:
    """``use`` the first way that can be connected to. Whoever gets the session closes it."""
    unreachable: aiohttp.ClientConnectorError | None = None
    failed = ""
    for way in access.ways:
        session = aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(path=way.socket) if way.socket else None
        )
        try:
            got = await use(session, way)
        except aiohttp.ClientConnectorError as err:
            await session.close()
            unreachable, failed = err, type(err.os_error).__name__
            continue
        except BaseException as err:
            await session.close()  # and the connection with it
            if isinstance(err, aiohttp.ClientError | HaDevicesError):
                access.took(way, failed)  # it was reached, and refused
            raise
        access.took(way, failed)
        return session, got
    raise unreachable or HaDevicesError(UNAVAILABLE)


async def sign_in(
    access: Access, path: str = WS_PATH, *, max_message: int = _MAX_MESSAGE_BYTES
) -> tuple[aiohttp.ClientSession, aiohttp.ClientWebSocketResponse]:
    """A new connection to Home Assistant, over the first way that can be connected to.

    Whoever gets it closes both, the session last.
    """

    async def connect(session: aiohttp.ClientSession, way: Way) -> aiohttp.ClientWebSocketResponse:
        # Plain WebSocket by necessity: the Supervisor serves its API, and this
        # proxy, only over plain HTTP, on its socket and on the host's internal
        # network. There is no TLS endpoint to use, so the Semgrep
        # insecure-WebSocket rule is suppressed on this line only.
        url = f"ws://{way.authority}{path}"  # nosemgrep
        ws = await session.ws_connect(url, max_msg_size=max_message, autoping=True, heartbeat=30)
        await _authenticate(ws, way.token)
        return ws

    return await _over_a_way(access, connect)


async def _add_for_boards(session: aiohttp.ClientSession, way: Way) -> None:
    """Fill in the integration's set-up form as an administrator would who has no Biscuit."""
    # Plain HTTP by necessity, as above.
    flows = f"http://{way.authority}{FLOW_PATH}"
    headers = {"Authorization": f"Bearer {way.token}"} if way.token else {}

    async def post(url: str, fields: dict[str, str]) -> dict[str, Any]:
        async with session.post(url, json=fields, headers=headers) as answer:
            if answer.status in (401, 403):
                raise HaDevicesError(UNAUTHORIZED)
            if answer.status != 200:
                raise HaDevicesError(BAD_RESPONSE)
            body = bytearray()
            async for part in answer.content.iter_any():
                body += part
                if len(body) > _MAX_MESSAGE_BYTES:
                    raise HaDevicesError(BAD_RESPONSE)
            try:
                said = json.loads(body)
            except ValueError:
                raise HaDevicesError(BAD_RESPONSE) from None
            if not isinstance(said, dict):
                raise HaDevicesError(BAD_RESPONSE)
            return said

    form = await post(flows, {"handler": INTEGRATION})
    flow = form.get("flow_id")
    if form.get("step_id") != "user" or not isinstance(flow, str) or not _FLOW.fullmatch(flow):
        raise HaDevicesError(BAD_RESPONSE)
    done = await post(f"{flows}/{flow}", {"address": _ONLY_BOARDS})
    if done.get("type") not in ("create_entry", "abort"):
        # An integration that does not know the choice asks on. Do not leave its form open.
        async with session.delete(f"{flows}/{flow}", headers=headers):
            raise HaDevicesError(INTEGRATION_OUTDATED)


def _of_a_biscuit(entry: dict[str, Any]) -> bool:
    """Not the one for other boards, which has no settings. Only a loaded one says so."""
    return entry.get("state") != "loaded" or entry.get("supports_options") is not False


async def _authenticate(ws: aiohttp.ClientWebSocketResponse, token: str) -> None:
    if (await receive(ws)).get("type") != "auth_required":
        raise HaDevicesError(BAD_RESPONSE)
    # The Supervisor waits for this message on its socket too, where it knows
    # already who is asking and reads nothing in it.
    await ws.send_str(json.dumps({"type": "auth"} | ({"access_token": token} if token else {})))
    verdict = (await receive(ws)).get("type")
    if verdict == "auth_invalid":
        log.warning("Home Assistant refused this app")
        raise HaDevicesError(UNAUTHORIZED)
    if verdict != "auth_ok":
        raise HaDevicesError(BAD_RESPONSE)


async def receive(ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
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


class _Link:
    """An open connection to Home Assistant, and who waits for an answer on it."""

    reader: asyncio.Task[None]

    def __init__(self, session: aiohttp.ClientSession, ws: aiohttp.ClientWebSocketResponse) -> None:
        self.session = session
        self.ws = ws
        self.waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.answers = 0
        self.fit: str | None = None  # see HaDevices.fit


class HaDevices:
    """Client for the ``the_cookie_jar`` WebSocket commands."""

    def __init__(
        self,
        access: Access,
        path: str = WS_PATH,
        *,
        timeout: float = _TIMEOUT_SECONDS,
        command_timeout: float = _COMMAND_SECONDS,
    ):
        if not access.ways:
            raise ValueError("a way to the Supervisor is required")
        self._access = access
        self._path = path
        self._timeout = timeout
        self._command_timeout = command_timeout
        self._link: _Link | None = None
        # The Biscuits that a command went to under the integration's earlier name.
        self._under_old_name: set[str] = set()
        self._readers: set[asyncio.Task[None]] = set()
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()
        self._loading = asyncio.Lock()

    @property
    def fit(self) -> str | None:
        """What the last list over this connection says of the integration's version.

        One of handshake's words, "" when it is not there, or ``None`` when that has
        to be asked.
        """
        return self._link.fit if self._link is not None else None

    async def devices(self) -> list[dict[str, Any]]:
        """Every Biscuit in Home Assistant, those under the old name included.

        Both names answer while Biscuits are being taken over, one by one. One
        that both have is The Cookie Jar's: it holds the connection.
        """
        ours, old = await self._listed(INTEGRATION), await self._listed(LEGACY_INTEGRATION)
        if ours is None and old is None:
            raise HaDevicesError(INTEGRATION_MISSING)
        devices = ours or []
        known = {device["address"] for device in devices} - {""}
        devices += [device for device in old or [] if device["address"] not in known]
        return sorted(devices[:_MAX_DEVICES], key=lambda d: (d["name"].lower(), d["device_id"]))

    async def _listed(self, name: str) -> list[dict[str, Any]] | None:
        """The Biscuits that the integration of this name has; ``None`` without one."""
        message: dict[str, object] = {"type": f"{name}/devices"}
        if name == INTEGRATION:
            # The integration says in Home Assistant when the two do not go together.
            message.update(api=handshake.API, oldest=handshake.API_OLDEST, version=__version__)
        link, answer = await self._exchange(message)
        try:
            result = _result(answer, message["type"])
        except HaDevicesError as err:
            if err.code == INTEGRATION_MISSING:
                if name == INTEGRATION:
                    link.fit = ""
                return None
            if err.code != COMMAND_REFUSED or name != INTEGRATION:
                raise
            result = {}  # It does not know the fields, and so states no version.
        if not isinstance(result, dict):
            raise HaDevicesError(BAD_RESPONSE)
        if name == INTEGRATION:
            # First: what else it answers may not be what it looks like.
            link.fit = handshake.fits(result.get("api"), result.get("oldest"))
            _refuse_misfit(link.fit)
        raw = result.get("devices")
        if not isinstance(raw, list):
            raise HaDevicesError(BAD_RESPONSE)
        return [d for d in (_device(item) for item in raw[:_MAX_DEVICES]) if d is not None]

    async def command(
        self,
        device_id: object,
        key: object,
        *,
        args: object = "",
        confirm: object = "",
        user: str | None = None,
        objection: Objection | None = None,
    ) -> str:
        """Run a catalogue command. ``user``: the id of who asked for it, if anybody is known.

        ``objection`` can hold it back until the moment that it is sent.
        """
        fields = validate_command(device_id, key, args, confirm)
        result = await self._ask("command", user, objection, **fields)
        if not isinstance(result, dict) or result.get("sent") != fields["key"]:
            raise HaDevicesError(BAD_RESPONSE)
        return fields["key"]

    def in_order(self, device_id: str) -> bool:
        """Whether commands to this Biscuit are carried out in the order that they are given.

        The integration under its earlier name first reads or writes a file for each,
        and sends them in the order in which that is done. So it is given one after
        the other has been answered, a Stop too.
        """
        return device_id not in self._under_old_name

    async def gates(self, device_id: str, key: str) -> bool:
        """Whether the integration that has this Biscuit knows ``key`` for an attack, if it is one.

        The app can be newer than the integration, which is what enforces the
        interlocks.
        """
        if key not in _ATTACKS_SINCE:
            return True
        for device in await self.devices():
            if device["device_id"] == device_id:
                return set(device["topics"]) != _TOPICS_BEFORE
        raise HaDevicesError(DEVICE_NOT_FOUND)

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
            return await self._ask(f"observations{verb}", device_id=device_id, **fields)
        except HaDevicesError as err:
            if err.code not in (INTEGRATION_MISSING, DEVICE_NOT_FOUND):
                raise
            # It is there and does not know the command: an older one. Or Biscuit
            # Recon has this Biscuit, and is. Neither of the two is there while Home
            # Assistant is starting: that is no question of versions.
            outdated = (
                err.code == INTEGRATION_MISSING and await self._listed(INTEGRATION) is not None
            )
            old = await self._listed(LEGACY_INTEGRATION) or []
            if outdated or any(device["device_id"] == device_id for device in old):
                raise HaDevicesError(INTEGRATION_OUTDATED) from None
            raise

    async def capture_start(
        self, device_id: object, *, seconds: int, lines: int, user: str | None = None
    ) -> None:
        """Open a window on the Biscuit's raw lines; the integration limits it again."""
        await self._capture("start", device_id, user, seconds=seconds, lines=lines)

    async def capture_fetch(self, device_id: object, since: int) -> CapturePage:
        answer = await self._capture("fetch", device_id, since=since, limit=CAPTURE_PAGE)
        return _capture_page(answer, since)

    async def capture_stop(self, device_id: object) -> None:
        await self._capture("stop", device_id)

    async def capture_clear(self, device_id: object) -> None:
        """Have the integration drop the raw lines it holds."""
        await self._capture("clear", device_id)

    async def _capture(
        self, verb: str, device_id: object, user: str | None = None, **fields: int
    ) -> object:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise HaDevicesError(BAD_REQUEST, "device_id")
        return await self._ask(f"capture/{verb}", user, device_id=device_id, **fields)

    async def loaded_version(self) -> str | None:
        """The version of the integration Home Assistant has loaded.

        That is what was in place when Home Assistant started, set up or not:
        ``None`` when nothing was, "" when it does not say.
        """
        try:
            manifest = await self._request({"type": "manifest/get", "integration": INTEGRATION})
        except HaDevicesError as err:
            if err.code == DEVICE_NOT_FOUND:
                return None
            raise
        return _text(manifest.get("version")) if isinstance(manifest, dict) else ""

    async def added(self) -> int:
        """How many Biscuits are set up in Home Assistant, running or not."""
        return sum(map(_of_a_biscuit, await self._entries(INTEGRATION)))

    async def left_behind(self) -> int:
        """How many Biscuits are still set up under the integration's old name."""
        return len(await self._entries(LEGACY_INTEGRATION))

    async def load_for_boards(self) -> None:
        """Have Home Assistant load the integration also where nobody has a Biscuit.

        Home Assistant loads an integration that has an entry, and one is made here when
        there is none. It has no settings, no device and no entity, and is listed under
        Devices & services as "Other boards". Nothing is done while the integration is
        not in place, or when an administrator has disabled an entry of it.
        """
        async with self._loading:
            if await self._entries(INTEGRATION) or await self.loaded_version() is None:
                return
            try:
                async with asyncio.timeout(_COMMAND_SECONDS):
                    session, _ = await _over_a_way(self._access, _add_for_boards)
            except (aiohttp.ClientError, OSError):
                raise HaDevicesError(UNAVAILABLE) from None
        await session.close()
        log.info("added an entry for other boards to The Cookie Jar in Home Assistant")

    async def _entries(self, name: str) -> list[dict[str, Any]]:
        entries = await self._request({"type": "config_entries/get", "domain": name})
        if not isinstance(entries, list):
            raise HaDevicesError(BAD_RESPONSE)
        return [e for e in entries if isinstance(e, dict) and e.get("source") != "ignore"]

    async def serial_ports(self) -> object:
        """Home Assistant's list of serial ports, for ``ports.read_ports``.

        ``None`` when it has no such list (before 2026.5). Before 2026.9 the list does
        not say who uses a port, and the question for that is refused.
        """
        message: dict[str, object] = {"type": "usb/list_serial_ports"}
        for asked in ({**message, "include_usage": True}, message):
            try:
                return await self._request(asked)
            except HaDevicesError as err:
                if err.code == INTEGRATION_MISSING:
                    return None
                if err.code != COMMAND_REFUSED or asked is message:
                    raise
        return None  # pragma: no cover - the second question returns or raises

    async def notify(self, notification_id: str, title: str, message: str) -> None:
        """Show a notification in Home Assistant, in place of one with this id."""
        await self._action(
            "persistent_notification",
            "create",
            {"notification_id": notification_id, "title": title, "message": message},
        )

    async def restart(self) -> None:
        """Restart Home Assistant, unless its own check finds a reason not to."""
        await self.loaded_version()  # is it there at all?
        try:
            await self._action("homeassistant", "restart", {}, timeout=_RESTART_SECONDS)
        except HaDevicesError as err:
            # It went away before it answered: that is what was asked of it.
            if err.code != UNAVAILABLE:
                raise

    async def _action(
        self, domain: str, action: str, data: dict[str, str], *, timeout: float | None = None
    ) -> None:
        await self._request(
            {"type": "call_service", "domain": domain, "service": action, "service_data": data},
            timeout=timeout,
        )

    async def close(self) -> None:
        async with self._lock:
            for reader in (readers := list(self._readers)):
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)

    async def _ask(
        self,
        command: str,
        user: str | None = None,
        objection: Objection | None = None,
        /,
        **fields: object,
    ) -> object:
        """Send one of the integration's commands for a Biscuit, under its old name if need be.

        Nothing is run for a name Home Assistant does not know, nor for a Biscuit
        that the integration of that name does not have. So asking again cannot
        send a command twice. An integration that does not go together with this app
        is not asked, nor one that has not said yet whether it does. Except to stop
        something: refusing that would be the worse mistake. For the same reason an
        integration that is not known to go together with this app is not told who
        asked: one that does not know the field refuses the whole message.
        """
        names: tuple[str, ...] = (INTEGRATION, LEGACY_INTEGRATION)
        judged_on = None
        if not _stops(command, fields.get("key")):
            if not self.fit:
                # Not known, or not there and perhaps there by now.
                await self._listed(INTEGRATION)
            judged_on = self._link
            if judged_on is None or judged_on.fit is None:
                raise HaDevicesError(UNAVAILABLE)  # gone again in the meantime
            _refuse_misfit(judged_on.fit)
            if not judged_on.fit:
                # It may appear at any moment, and has to be asked first then.
                names = (LEGACY_INTEGRATION,)
        refusal = HaDevicesError(INTEGRATION_MISSING)
        for name in names:
            ours, acts = name == INTEGRATION, command == "command"
            if acts and not ours:
                self._under_old_name.add(str(fields["device_id"]))
            try:
                return await self._request(
                    {"type": f"{name}/{command}", **fields},
                    # A Stop waits for what the old one is doing, so that gets less time.
                    timeout=None if ours else self._timeout,
                    judged_on=judged_on,
                    user=user if ours else None,
                    acts=acts,
                    objection=objection,
                )
            except HaDevicesError as err:
                if err.code == DEVICE_NOT_FOUND:
                    refusal = err
                elif err.code != INTEGRATION_MISSING:
                    raise
        raise refusal

    # -- connection ---------------------------------------------------------

    async def _request(
        self,
        message: dict[str, Any],
        *,
        timeout: float | None = None,
        judged_on: _Link | None = None,
        user: str | None = None,
        acts: bool = False,
        objection: Objection | None = None,
    ) -> object:
        """Ask one thing, and wait for its answer; others can be asked meanwhile."""
        _link, answer = await self._exchange(
            message,
            timeout=timeout,
            judged_on=judged_on,
            user=user,
            acts=acts,
            objection=objection,
        )
        return _result(answer, message["type"])

    async def _exchange(
        self,
        message: dict[str, Any],
        *,
        timeout: float | None = None,
        judged_on: _Link | None = None,
        user: str | None = None,
        acts: bool = False,
        objection: Objection | None = None,
    ) -> tuple[_Link, dict[str, Any]]:
        """The answer to one message, and the connection it came over.

        ``judged_on``: only while this connection is in use. When it is gone Home
        Assistant may have been restarted, and what is behind the next one has not
        said its version. ``user``: told to an integration that has, and that goes
        together with this app. ``acts``: it is a command for a Biscuit. That has more
        time, and no answer to it does not mean that nothing was done.
        """
        link: _Link | None = None
        number = before = 0
        given = False
        if timeout is None:
            timeout = self._command_timeout if acts else self._timeout
        try:
            async with asyncio.timeout(timeout):
                # One opens the connection while the others wait for it.
                async with self._lock:
                    if judged_on is not None and judged_on is not self._link:
                        raise HaDevicesError(UNAVAILABLE)
                    link = await self._connection()
                    if objection is not None and (why := objection()):
                        raise HaDevicesError(why)
                    if user and link.fit in handshake.TOGETHER:
                        message = {**message, "user": user}
                    # Home Assistant takes them in rising order only.
                    number = next(self._ids)
                    answered = link.waiting[number] = asyncio.get_running_loop().create_future()
                    before = link.answers
                    given = True
                    await link.ws.send_str(json.dumps({"id": number, **message}))
                return link, await answered
        except HaDevicesError:
            if acts and given:  # the connection ended before the answer came
                raise HaDevicesError(OUTCOME_UNKNOWN) from None
            raise
        except (TimeoutError, aiohttp.ClientError, OSError) as exc:
            # Slow to carry out one thing is not gone: other answers still come.
            if link is self._link and link is not None and link.answers == before:
                self._link = None  # the next question opens another
            log.warning("Home Assistant did not answer: %s", type(exc).__name__)
            raise HaDevicesError(OUTCOME_UNKNOWN if acts and given else UNAVAILABLE) from None
        finally:
            if link is not None:
                link.waiting.pop(number, None)
                if link is not self._link and not link.waiting:
                    link.reader.cancel()  # which closes it: nobody uses it any more

    async def _connection(self) -> _Link:
        if self._link is not None:
            return self._link
        session, ws = await sign_in(self._access, self._path)
        log.info("connected to Home Assistant for proxied Biscuits")
        link = self._link = _Link(session, ws)
        link.reader = asyncio.create_task(self._read(link))
        self._readers.add(link.reader)
        link.reader.add_done_callback(self._readers.discard)
        return link

    async def _read(self, link: _Link) -> None:
        """Hand every answer to whoever waits for it, until the connection ends."""
        code = UNAVAILABLE
        try:
            while True:
                answer = await receive(link.ws)
                link.answers += 1
                number = answer.get("id")
                waiting = link.waiting.get(number) if isinstance(number, int) else None
                # Somebody who gave up waiting is no longer listed, and nothing
                # is subscribed to: any other answer is skipped.
                if waiting is not None and not waiting.done():
                    waiting.set_result(answer)
        except HaDevicesError as err:
            code = err.code
        finally:
            if self._link is link:
                self._link = None
            for waiting in link.waiting.values():
                if not waiting.done():
                    waiting.set_exception(HaDevicesError(code))
            await link.ws.close()
            await link.session.close()
