"""Keeps what the app's own devices hear: this app's Biscuit, those of Home Assistant, the
boards and the radio (ADR-0093).

What they hear is shown while they listen, from memory, and gone after half an hour. For each
of them an administrator can switch on that it is kept. Then it goes to the upload receiver,
like the live data of any other device (``receiver/wardrive_receiver/service/live.py``): into
one archive and one index, thinned, counted against the same limit and deleted by age.

* **Off until it is switched on**, for one device at a time, and on record in the audit log.
* **What is kept is what is shown.** The lists hold what ``sighting.py`` lets through, so a
  Bluetooth device has the name that the operator's ``mac_mode`` gives it. Left out are Wi-Fi
  clients, which are people's devices, and what an iBeacon calls itself, which names one
  device for good. Of the radio: tyres, key fobs and everything else without a number.
* **What was heard before** it was switched on is not kept afterwards.
* **Nothing twice, and nothing lost** while the receiver is away: a batch has a number, waits
  here until it is confirmed, and the next is made after that.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Protocol, TypeGuard

import aiohttp

from .files import write_json_atomic
from .ha_devices import HaDevices, HaDevicesError
from .heard import MAX_DISCONNECTS, MAX_ENTRIES, MAX_FOUND, MAX_SEARCHED
from .parser import BISCUIT, FLOCK, META, NYANBOX, PINEAPPLE, PWNAGOTCHI
from .receiver_errors import ReceiverError, ReceiverUnavailable
from .sighting import ACCESS_POINT, BLUETOOTH, DISCONNECT, FOUND, LOW_POWER

if TYPE_CHECKING:
    from .boards import BoardService
    from .runner import Runner

log = logging.getLogger("biscuit_bridge.recorder")

Line = dict[str, Any]

EVERY_SECONDS: Final = 20.0
#: One device is written down again after so long, or when it is so much nearer.
AGAIN_SECONDS: Final = 60.0
NEARER_DB: Final = 10
MAX_BATCH: Final = 400
#: Batches of results of the radio in one round, after a time in which nobody took them.
_MOST_AT_ONCE: Final = 5
_WHOLE_LIST: Final = MAX_ENTRIES + MAX_FOUND + MAX_SEARCHED + MAX_DISCONNECTS

#: The kinds of origin, in the order in which they are listed.
LOCAL, IN_HA, BOARD, RADIO = "local", "ha", "board", "radio"

_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}")
_LONG_ADDRESS = re.compile(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){7}")
_NO_WORD = re.compile(r"[^A-Za-z0-9_.+/() -]")
_BEACON = re.compile(r"[0-9A-F-]{32,36} \d{1,5}/\d{1,5}")
_RESULT = re.compile(r"[A-Za-z0-9_-]{1,64}")

#: The categories of the index for what a scan was looking for.
_FOUND_AS: Final = {
    PWNAGOTCHI: "PWNAGOTCHI",
    PINEAPPLE: "WIFI_PINEAPPLE",
    FLOCK: "FLOCK",
    META: "META_SMART_GLASSES",
    NYANBOX: "NYANBOX",
    BISCUIT: "BISCUIT",
    DISCONNECT: "DISCONNECT_FRAMES",
}
#: And for what the firmware says that a Bluetooth device is.
_TYPES: Final = {
    "AIRTAG": "AIRTAG",
    "AXON": "AXON",
    "DULT": "DULT_TRACKER",
    "FMNA": "FMNA_TRACKER",
    "IBEACON": "IBEACON",
    "MESHTASTIC": "MESHTASTIC",
}


# -- lines ---------------------------------------------------------------------------


def _word(text: str) -> str:
    return _NO_WORD.sub("", text).strip(" ._+/()-")[:64]


def _hex(name: str, most: int) -> str:
    return name.encode("utf-8", "replace")[:most].hex()


def _who(shown: str) -> Line:
    if _ADDRESS.fullmatch(shown):
        return {"mac": shown.upper()}
    return {"id": shown[:64]}


def as_line(item: dict[str, Any], heard: int, at_ms: int) -> Line | None:
    """An entry of a live list as a device line, or nothing if it is not one to be kept."""
    shown, name, detail = str(item["id"]), str(item["name"]), str(item["detail"])
    line: Line = {"ts": at_ms, "n": max(1, heard)}
    if item["rssi"] is not None:
        line["rssi"] = item["rssi"]
    kind = item["kind"]
    if kind == ACCESS_POINT and _ADDRESS.fullmatch(shown):
        line |= {"t": "wifi", "mac": shown, "ch": item["channel"]}
        # A network's name is 32 bytes at most.
        line |= {"ssid_hex": _hex(name, 32), "auth": _word(detail)}
    elif kind == BLUETOOTH and shown:
        said = detail.upper()
        line |= {"t": "ble", **_who(shown), "found": _TYPES.get(said)}
        if said == "CLASSIC":
            line["classic"] = True
        if not _BEACON.fullmatch(name):
            line["name_hex"] = _hex(name, 128)
    elif kind == FOUND and shown and item["what"] in _FOUND_AS:
        what = item["what"]
        if what == DISCONNECT and shown != item["network"]:
            return None  # a phone that leaves its network, not somebody who throws it out
        radio = "wifi" if what in (PWNAGOTCHI, PINEAPPLE, DISCONNECT) else "ble"
        line |= {"t": "find", **_who(shown), "found": _FOUND_AS[what], "radio": radio}
        line |= {"ch": item["channel"], "how": _word(detail)}
        # A network's own address says all; every Pwnagotchi has the same, and a name.
        line["name_hex"] = _hex(name, 128)
    elif kind == LOW_POWER and shown:
        who = {"mac": shown.upper()} if _LONG_ADDRESS.fullmatch(shown) else {"id": shown[:64]}
        line |= {"t": "zigbee", **who, "ch": item["channel"], "net": item["network"] or None}
        line["encrypted"] = detail == "encrypted"
    else:
        return None
    return {name: value for name, value in line.items() if value not in (None, "")}


#: What the radio calls it, and how it is written in a line.
_FLIES: Final[dict[str, tuple[str, Callable[[float], float]]]] = {
    "altitude_ft": ("alt_ft", round),
    "speed_kn": ("knots", float),
    "course_deg": ("track", float),
    "latitude": ("at_lat", float),
    "longitude": ("at_lon", float),
}
_NO_READING: Final = frozenset({"latitude", "longitude"})


def _is_number(value: object) -> TypeGuard[float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def result_as_line(result: dict[str, Any]) -> Line | None:
    """What a decoder understood as a device line, or nothing if it is not one to be kept.

    ``subject`` of a sensor is a code already, made with a key of the platform.
    """
    fields, subject = result.get("fields"), result.get("subject")
    if result.get("simulated") is not False or not isinstance(fields, dict):
        return None
    if not isinstance(subject, str) or not subject:
        return None  # a tyre, a key fob, somebody's LoRa: heard, and not told apart
    try:
        at = datetime.fromisoformat(str(result.get("heard_at")))
        line: Line = {"ts": round(at.timestamp() * 1000)}
    except (ValueError, OverflowError):
        return None
    if _is_number(result.get("level_dbfs")):
        line["dbfs"] = result["level_dbfs"]
    if _is_number(result.get("frequency_hz")):
        line["khz"] = round(result["frequency_hz"] / 1000)
    kind = result.get("subject_kind")
    if kind == "sensor":
        numbers = {
            name: value
            for name, value in fields.items()
            if _is_number(value) and name not in _NO_READING
        }
        line |= {"t": "sensor", "model": _word(str(fields.get("model", ""))) or "unknown"}
        return line | {"id": subject[:64], "readings": dict(list(numbers.items())[:16]) or None}
    if kind not in ("aircraft", "ship", "station") or (kind == "station" and subject.isdigit()):
        return None  # a buoy or a station on the coast has a number, and is no amateur's
    line |= {"t": kind, "id": subject}
    for theirs, (ours, form) in _FLIES.items():
        if _is_number(value := fields.get(theirs)):
            line[ours] = form(value)
    name = fields.get("call_sign") if kind == "aircraft" else fields.get("name")
    if isinstance(name, str) and name:
        line["name_hex"] = _hex(name, 64)
    if isinstance(fields.get("squawk"), str):
        line["squawk"] = fields["squawk"]
    return line


# -- origins -------------------------------------------------------------------------


class NotNow(Exception):
    """Where it comes from does not answer. ``code`` is a fixed word."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Reader(Protocol):
    """What there is to read at an origin."""

    #: Kept with the switch, for an origin that knows how far it was read.
    mark: str

    async def begin(self) -> None:
        """Begin now: what was heard until here is not taken."""

    async def take(self) -> list[Line]:
        """What is new, in lines. Not asked again before those are stored."""


@dataclass(frozen=True)
class Origin:
    """A device of the app that can hear something."""

    kind: str
    id: str
    name: str
    reader: Callable[[], Reader]

    @property
    def key(self) -> str:
        return f"{self.kind}/{self.id}"


@dataclass(slots=True)
class _Known:
    seen: int
    written_at: float
    rssi: int | None


class FromAList:
    """Of a live list (``heard.py``): what was heard since it was read the last time."""

    mark = ""

    def __init__(
        self,
        read: Callable[[], Awaitable[Sequence[dict[str, Any]]]],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._read = read
        self._clock = clock
        self._known: dict[str, _Known] = {}
        self._begun = False

    async def begin(self) -> None:
        now = self._clock()
        self._known = {
            one["ref"]: _Known(one["seen"], now - one["last_age"], one["rssi"])
            for one in await self._read()
        }
        self._begun = True

    async def take(self) -> list[Line]:
        if not self._begun:
            await self.begin()
            return []
        now = self._clock()
        known, self._known = self._known, {}
        lines = []
        for one in await self._read_or(known):
            before = known.get(one["ref"])
            if before is not None and one["seen"] < before.seen:
                before = None  # the list was emptied, and this counts from the beginning
            rssi = one["rssi"]
            is_nearer = (
                before is not None
                and rssi is not None
                and before.rssi is not None
                and rssi - before.rssi >= NEARER_DB
            )
            if before is not None and (
                one["seen"] == before.seen
                or (now - before.written_at < AGAIN_SECONDS and not is_nearer)
            ):
                self._known[one["ref"]] = before
                continue
            heard = one["seen"] - (before.seen if before is not None else 0)
            line = as_line(one, heard, round((now - one["last_age"]) * 1000))
            self._known[one["ref"]] = _Known(one["seen"], now, rssi)
            if line is not None:
                lines.append(line)
        return lines

    async def _read_or(self, known: dict[str, _Known]) -> Sequence[dict[str, Any]]:
        try:
            return await self._read()
        except BaseException:
            self._known = known
            raise


class FromTheRadio:
    """What the decoders of the software radio understood (``sdr/``), by its own interface."""

    _BASE: Final = "http://radio/api/v1/decoder-results"
    _PAGE: Final = 400
    _LARGEST: Final = 8 * 1024 * 1024
    _TIMEOUT: Final = aiohttp.ClientTimeout(total=20, sock_connect=5)

    def __init__(self, socket: str, mark: str = "") -> None:
        self._socket = socket
        self.mark = mark

    async def begin(self) -> None:
        # Without a mark the newest comes first.
        results = await self._ask({"limit": "1"})
        self.mark = _id(results[0]) if results else ""

    async def take(self) -> list[Line]:
        if not self.mark:
            # Nothing had been heard yet when this began, so all that there is came later.
            results = (await self._ask({"limit": str(self._PAGE)}))[::-1]
        else:
            results = await self._ask({"limit": str(self._PAGE), "after": self.mark})
        if results:
            self.mark = _id(results[-1])
        return [line for line in map(result_as_line, results) if line is not None]

    async def _ask(self, query: dict[str, str]) -> list[dict[str, Any]]:
        try:
            async with (
                aiohttp.ClientSession(
                    connector=aiohttp.UnixConnector(path=self._socket), timeout=self._TIMEOUT
                ) as line,
                line.get(
                    self._BASE,
                    params=query,
                    headers={"X-Sdr-Person": "home-assistant"},
                    allow_redirects=False,
                ) as response,
            ):
                raw = await response.content.read(self._LARGEST + 1)
                while len(raw) <= self._LARGEST and (more := await response.content.read(1 << 16)):
                    raw += more
        except (TimeoutError, aiohttp.ClientError, OSError):
            raise NotNow("away") from None
        if response.status == 404:
            raise NotNow("no_decoders")
        try:
            said = json.loads(raw) if len(raw) <= self._LARGEST else None
        except ValueError:
            said = None
        results = said.get("results") if isinstance(said, dict) else None
        if response.status != 200 or not isinstance(results, list):
            raise NotNow("away")
        return [one for one in results if isinstance(one, dict) and _id(one)]


def _id(result: dict[str, Any]) -> str:
    found = result.get("result_id")
    return found if isinstance(found, str) and _RESULT.fullmatch(found) else ""


def origins(
    runner: Runner, ha: HaDevices | None, boards: BoardService | None, radio: str
) -> Callable[[], Awaitable[list[Origin]]]:
    """Every device of the app that can hear something, whether it listens now or not."""

    async def from_this_app() -> Sequence[dict[str, Any]]:
        items: list[dict[str, Any]] = runner.heard.snapshot(_WHOLE_LIST)["items"]
        return items

    def from_ha(client: HaDevices, device_id: str) -> Callable[[], Reader]:
        async def read() -> Sequence[dict[str, Any]]:
            try:
                items: list[dict[str, Any]] = (await client.heard(device_id))["items"]
            except HaDevicesError as err:
                raise NotNow(err.code) from None
            return items

        return lambda: FromAList(read)

    def from_board(service: BoardService, device_id: str) -> Callable[[], Reader]:
        async def read() -> Sequence[dict[str, Any]]:
            items: list[dict[str, Any]] = service.snapshot(device_id, _WHOLE_LIST)["items"]
            return items

        return lambda: FromAList(read)

    async def listed() -> list[Origin]:
        name = "Biscuit on this app's own connection"
        found = [Origin(LOCAL, "biscuit", name, lambda: FromAList(from_this_app))]
        if ha is not None:
            try:
                devices = await ha.devices()
            except HaDevicesError as err:
                log.debug("the Biscuits in Home Assistant are not known now: %s", err.code)
                devices = []
            for one in devices:
                made = from_ha(ha, one["device_id"])
                found.append(Origin(IN_HA, one["device_id"], one["name"] or "Biscuit", made))
        for board in boards.ids() if boards is not None else ():
            made = from_board(boards, board)  # type: ignore[arg-type]
            found.append(Origin(BOARD, board, boards.name(board), made))  # type: ignore[union-attr]
        if radio:
            what = "Radio: what its decoders understand"
            found.append(Origin(RADIO, "decoders", what, lambda: FromTheRadio(radio)))
        return found

    return listed


# -- the recorder ----------------------------------------------------------------------


class Receiver(Protocol):
    """Where it goes (``receiver_admin.ReceiverAdmin``)."""

    async def keep(
        self, *, kind: str, one: str, name: str, session: str, number: int, lines: Sequence[Line]
    ) -> int: ...


@dataclass(slots=True)
class _Kept:
    """One origin that is switched on, for as long as the app runs."""

    name: str
    mark: str = ""
    reader: Reader | None = None
    session: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    number: int = 0
    waiting: deque[list[Line]] = field(default_factory=deque)
    stored: int = 0
    last_at: float | None = None
    problem: str = ""


async def _begun(origin: Origin, mark: str = "") -> Reader:
    """Read on from the mark, or from now."""
    reader = origin.reader()
    if mark:
        reader.mark = mark
    else:
        await reader.begin()
    return reader


class Recorder:
    """The switches, and the round that serves those that are on."""

    def __init__(
        self,
        path: Path,
        receiver: Receiver,
        listed: Callable[[], Awaitable[list[Origin]]],
        *,
        every: float = EVERY_SECONDS,
    ) -> None:
        self._path = path
        self._receiver = receiver
        self._listed = listed
        self._every = every
        self._changing = asyncio.Lock()
        self._on = self._load()

    def _load(self) -> dict[str, _Kept]:
        """A file that cannot be read keeps nothing: that is what was never asked for."""
        try:
            said = json.loads(self._path.read_text("utf-8"))
            return {
                str(key): _Kept(str(one["name"]), str(one.get("mark", "")))
                for key, one in said["on"].items()
            }
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.error("which devices are to be kept cannot be read: none is, until it is chosen")
            return {}

    async def _save(self) -> None:
        on = {key: {"name": one.name, "mark": one.mark} for key, one in self._on.items()}
        await asyncio.to_thread(write_json_atomic, self._path, {"version": 1, "on": on})

    async def status(self) -> list[dict[str, Any]]:
        """Every origin with its switch. One that is on and away now is there too."""
        found = {origin.key: origin.name for origin in await self._listed()}
        now = time.monotonic()
        return [
            {
                "key": key,
                "kind": key.partition("/")[0],
                "name": found.get(key) or self._on[key].name,
                "is_there": key in found,
                "is_on": (one := self._on.get(key)) is not None,
                "stored": one.stored if one else 0,
                "last_age": round(now - one.last_at) if one and one.last_at else None,
                "problem": one.problem if one else "",
            }
            for key in (*found, *(key for key in self._on if key not in found))
        ]

    async def switch(self, key: str, on: bool) -> bool:
        """Keep what this one hears from now on, or no more of it. Whether it is known."""
        async with self._changing:
            if not on:
                if self._on.pop(key, None) is None:
                    return any(origin.key == key for origin in await self._listed())
                await self._save()
                return True
            if key in self._on:
                return True
            origin = next((one for one in await self._listed() if one.key == key), None)
            if origin is None:
                return False
            kept = self._on[key] = _Kept(origin.name)
            try:
                kept.reader = await _begun(origin)
                kept.mark = kept.reader.mark
            except NotNow as err:
                kept.problem = err.code
            await self._save()
            return True

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self._every)
            await self.round()

    async def round(self) -> None:
        if not self._on:
            return
        origins = {origin.key: origin for origin in await self._listed()}
        async with self._changing:
            for key, kept in list(self._on.items()):
                await self._serve(kept, origins.get(key), key)

    async def _serve(self, kept: _Kept, origin: Origin | None, key: str) -> None:
        for _ in range(_MOST_AT_ONCE):
            if not kept.waiting:
                if origin is None:
                    kept.problem = "away"
                    return
                kept.name = origin.name
                try:
                    if kept.reader is None:
                        kept.reader = await _begun(origin, kept.mark)
                    lines = await kept.reader.take()
                except NotNow as err:
                    kept.problem = err.code
                    return
                kept.waiting.extend(
                    lines[at : at + MAX_BATCH] for at in range(0, len(lines), MAX_BATCH)
                )
            while kept.waiting:
                if not await self._hand_over(kept, key):
                    return
            kept.problem = ""
            if kept.reader is None or kept.reader.mark == kept.mark:
                return
            # Only now: what was read before this is stored.
            kept.mark = kept.reader.mark
            await self._save()

    async def _hand_over(self, kept: _Kept, key: str) -> bool:
        """Whether the first batch that waits is stored now, or never will be."""
        kind, _, one = key.partition("/")
        try:
            stored = await self._receiver.keep(
                kind=kind,
                one=one,
                name=kept.name,
                session=kept.session,
                number=kept.number,
                lines=kept.waiting[0],
            )
        except ReceiverUnavailable as err:
            kept.problem = err.code
            return False
        except ReceiverError as err:
            if err.status == 409:
                # The receiver counts from somewhere else, as after a day of silence.
                kept.session, kept.number = secrets.token_urlsafe(24), 0
            elif err.status < 500:
                log.error("the receiver did not take what %s heard: %s", kind, err.code)
                kept.waiting.popleft()
            kept.problem = err.code
            return False
        kept.waiting.popleft()
        kept.number += 1
        kept.stored += stored
        if stored:
            kept.last_at = time.monotonic()
        return True
