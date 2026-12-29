"""Links to boards that Home Assistant reaches and the app does not (ADR-0070).

A Bluetooth proxy, the host's own Bluetooth and a serial port that an ESPHome device
offers over Wi-Fi all belong to Home Assistant. The app understands the boards. So this
module opens the link, passes lines of text down and bytes up, and gives neither a
meaning:

``the_cookie_jar/board/open``
    Open a link, to a console over Bluetooth (``address`` and ``console``) or to an
    ESPHome serial port (``port``). It is a subscription: what the board prints comes as
    events, and ending the subscription, or the connection to Home Assistant, closes the
    link. A last event says ``gone`` when the board went away by itself.

``the_cookie_jar/board/send``
    Send one line over a link of the same connection.

Both need an administrator. What may be sent is not up to the app: only a line on the
shared list of what receives (``core/board_links.py``) goes out, so these boards' attacks
cannot be started this way whatever the app says. Opening a link and a line that was not
on the list go on record (``docs/audit-log.md``).

The link itself is as safe as the board makes it. These consoles ask for no pairing, so
whoever is near enough can use them too; ``docs/devices/transit.md`` says so.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Callable
from contextlib import suppress
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import CONF_ADDRESS, DOMAIN
from .coordinator import BiscuitUnreachableError, _async_connectable_device
from .core import audit
from .core.board_links import (
    CONSOLES,
    DATA,
    END,
    FAILED,
    MAX_LINE,
    Console,
    command_frames,
    may_send,
    read_frame,
)
from .core.catalogue import ACTIVE
from .websocket import (
    _USER,
    ADMIN_REQUIRED,
    ERR_BUSY,
    ERR_REFUSED,
    ERR_UNREACHABLE,
    _async_is_admin,
    _caller,
)

_LOGGER = logging.getLogger(__name__)

TYPE_OPEN = f"{DOMAIN}/board/open"
TYPE_SEND = f"{DOMAIN}/board/send"

# A proxy has three connections to give by default, and the Biscuits need theirs.
MAX_LINKS = 4
CONNECT_TIMEOUT = 45.0
SEND_TIMEOUT = 10.0
# How long GhostESP's bridge may take to hand a command over before the next one goes.
HAND_OVER_TIMEOUT = 5.0
# What a board prints is passed on this often, not with each packet.
GATHER_SECONDS = 0.05
BAUD = 115200
_READ_SIZE = 4096
# The least that a Bluetooth packet carries, for a connection that does not say.
_LEAST_MTU = 23
_MTU_OVERHEAD = 3

# Why a link ended.
GONE_LOST = "lost"
GONE_BOARD = "board_not_connected"  # the bridge is there, the board behind it is not

ERR_NOT_ALLOWED = "not_allowed"
ERR_UNSUPPORTED = "not_supported"

_ADDRESS = vol.All(str, vol.Match(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}\Z"))
# An ESPHome device of this Home Assistant and nothing else: the library behind it would
# open a file of the host or any address of the network just the same.
_PORT = vol.All(str, vol.Match(r"esphome-hass://esphome/[^\s\x00-\x1f]{1,400}\Z"))


class BoardLink:
    """An open link. ``heard`` gets what the board prints, ``gone`` is called once."""

    def __init__(self, heard: Callable[[bytes], None], gone: Callable[[str], None]) -> None:
        self._heard = heard
        self._gone = gone
        self._gathered = bytearray()
        self._flush_at: asyncio.TimerHandle | None = None
        self._over = False
        self._sending = asyncio.Lock()

    async def async_send(self, line: str) -> None:
        async with self._sending, asyncio.timeout(SEND_TIMEOUT):
            if self._over:
                raise ConnectionError("the link has ended")
            await self._async_write(line.encode())

    async def async_close(self) -> None:
        self._over = True
        if self._flush_at is not None:
            self._flush_at.cancel()
        await self._async_shut()

    # -- for the kinds of link -----------------------------------------------------

    async def _async_write(self, line: bytes) -> None:
        raise NotImplementedError

    async def _async_shut(self) -> None:
        raise NotImplementedError

    @callback
    def _received(self, data: bytes) -> None:
        if self._over or not data:
            return
        self._gathered += data
        if self._flush_at is None:
            loop = asyncio.get_running_loop()
            self._flush_at = loop.call_later(GATHER_SECONDS, self._flush)

    @callback
    def _flush(self) -> None:
        self._flush_at = None
        if self._gathered:
            data = bytes(self._gathered)
            self._gathered.clear()
            self._heard(data)

    @callback
    def _ended(self, why: str) -> None:
        if self._over:
            return
        if self._flush_at is not None:
            self._flush_at.cancel()
        self._flush()
        self._over = True
        self._gone(why)


class BluetoothConsole(BoardLink):
    """A text console over Bluetooth, through a proxy or the host's own adapter."""

    def __init__(
        self, console: Console, heard: Callable[[bytes], None], gone: Callable[[str], None]
    ) -> None:
        super().__init__(heard, gone)
        self._console = console
        self._client: Any = None
        self._number = 0
        self._handed_over = asyncio.Event()

    async def async_open(self, hass: HomeAssistant, address: str) -> None:
        from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

        device = _async_connectable_device(hass, address)
        self._client = await establish_connection(
            BleakClientWithServiceCache,
            device,
            address,
            disconnected_callback=lambda _client: self._ended(GONE_LOST),
        )
        await self._client.start_notify(self._console.notify, self._notified)

    @callback
    def _notified(self, _char: object, data: bytearray) -> None:
        if not self._console.framed:
            self._received(bytes(data))
        elif (frame := read_frame(bytes(data))) is None:
            return
        elif frame.kind == DATA:
            self._received(frame.data)
        elif frame.kind == END and frame.number == self._number:
            self._handed_over.set()
        elif frame.kind == FAILED:
            self._ended(GONE_BOARD)
            self._handed_over.set()

    async def _async_write(self, line: bytes) -> None:
        room = max(_LEAST_MTU, int(getattr(self._client, "mtu_size", 0) or 0)) - _MTU_OVERHEAD
        if not self._console.framed:
            line += b"\n"
            for at in range(0, len(line), room):
                await self._put(line[at : at + room])
            return
        if not line:
            return  # the bridge refuses an empty command, and nothing is half typed there
        self._number += 1
        self._handed_over.clear()
        for frame in command_frames(line, self._number, room):
            await self._put(frame)
        # The bridge gives the board one command at a time, without a queue.
        with suppress(TimeoutError):
            async with asyncio.timeout(HAND_OVER_TIMEOUT):
                await self._handed_over.wait()
        if self._over:
            raise ConnectionError("the board did not get it")

    async def _put(self, data: bytes) -> None:
        # With an answer: a proxy may drop what it cannot send at once otherwise.
        await self._client.write_gatt_char(self._console.write, data, response=True)

    async def _async_shut(self) -> None:
        if self._client is not None:
            await self._client.disconnect()


class EspHomeSerial(BoardLink):
    """A serial port of an ESPHome device (``serial_proxy``), from Home Assistant 2026.5."""

    _reader: asyncio.StreamReader
    _writer: Any = None
    _reading: asyncio.Task[None] | None = None

    async def async_open(self, hass: HomeAssistant, port: str) -> None:
        from serialx import open_serial_connection

        self._reader, self._writer = await open_serial_connection(port, baudrate=BAUD)
        self._reading = hass.async_create_background_task(self._async_read(), "board link")

    async def _async_read(self) -> None:
        with suppress(OSError):
            while data := await self._reader.read(_READ_SIZE):
                self._received(data)
        self._ended(GONE_LOST)

    async def _async_write(self, line: bytes) -> None:
        self._writer.write(line + b"\n")
        await self._writer.drain()

    async def _async_shut(self) -> None:
        if self._reading is not None:
            self._reading.cancel()
        if self._writer is not None:
            self._writer.close()
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(1):
                    await self._writer.wait_closed()


class _Links:
    """The links that are open: what each goes to, and whose it is."""

    def __init__(self) -> None:
        self.targets: set[str] = set()
        self.open: dict[tuple[websocket_api.ActiveConnection, int], tuple[str, BoardLink]] = {}


_LINKS: HassKey[_Links] = HassKey(f"{DOMAIN}_board_links")


def _is_a_biscuit(hass: HomeAssistant, address: str) -> bool:
    return any(
        entry.data.get(CONF_ADDRESS) == address
        for entry in hass.config_entries.async_entries(DOMAIN)
    )


def _on_record(hass: HomeAssistant, record: dict[str, Any]) -> None:
    from . import _put_on_record

    _put_on_record(hass, record)


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_OPEN,
        vol.Required("to"): vol.Any(
            {vol.Required("address"): _ADDRESS, vol.Required("console"): vol.In(CONSOLES)},
            {vol.Required("port"): _PORT},
        ),
        vol.Optional("user"): _USER,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_open(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    number, to = msg["id"], msg["to"]
    links = hass.data.setdefault(_LINKS, _Links())
    caller = _caller(connection, msg)
    target = to.get("address") or to["port"]
    if caller.user is not None and not await _async_is_admin(hass, caller.user):
        connection.send_error(number, ERR_REFUSED, ADMIN_REQUIRED)
        return
    if target in links.targets or len(links.targets) >= MAX_LINKS or _is_a_biscuit(hass, target):
        # A Biscuit has a connection of its own, and room for one only.
        connection.send_error(number, ERR_BUSY, "in_use")
        return

    @callback
    def _heard(data: bytes) -> None:
        said = {"data": base64.b64encode(data).decode("ascii")}
        connection.send_message(websocket_api.event_message(number, said))

    @callback
    def _gone(why: str) -> None:
        connection.send_message(websocket_api.event_message(number, {"gone": why}))
        connection.subscriptions.pop(number, None)
        _close()

    link: BluetoothConsole | EspHomeSerial
    if "address" in to:
        link = BluetoothConsole(CONSOLES[to["console"]], _heard, _gone)
    else:
        link = EspHomeSerial(_heard, _gone)
    closed = False

    async def _async_close() -> None:
        try:
            await link.async_close()
        except Exception as exc:
            _LOGGER.debug("a board's link did not close in order (%s)", type(exc).__name__)
        finally:
            links.targets.discard(target)

    @callback
    def _close() -> None:
        """What Home Assistant calls when the subscription ends; it forgets that itself."""
        nonlocal closed
        if not closed:
            closed = True
            links.open.pop((connection, number), None)
            hass.async_create_task(_async_close(), "close a board's link")

    links.targets.add(target)
    attempt = audit.record(
        audit.ATTEMPT,
        "board.open",
        ACTIVE.value,
        caller,
        device=target,
        detail=to.get("console", ""),
    )
    _on_record(hass, attempt)
    # From here on the link ends with the connection that asked, also while it is opened.
    connection.subscriptions[number] = _close
    try:
        async with asyncio.timeout(CONNECT_TIMEOUT):
            await link.async_open(hass, target)
        if closed:
            # It went away meanwhile, or nobody waits for it any more.
            await _async_close()
            raise ConnectionError("closed while it was opened")
    except Exception as exc:
        code, reason = ERR_UNREACHABLE, "connect_failed"
        if isinstance(exc, ImportError):
            code, reason = ERR_UNSUPPORTED, "home_assistant_too_old"
        elif isinstance(exc, BiscuitUnreachableError):
            reason = str(exc.reachability)
        # The kind only: the text can hold an address.
        _LOGGER.debug("a board could not be reached (%s)", type(exc).__name__)
        _on_record(hass, audit.outcome(attempt, audit.FAILED, reason))
        connection.subscriptions.pop(number, None)
        _close()
        connection.send_error(number, code, reason)
        return
    links.open[connection, number] = (target, link)
    _on_record(hass, audit.outcome(attempt, audit.SENT))
    connection.send_result(number, {"open": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): TYPE_SEND,
        vol.Required("link"): vol.All(int, vol.Range(min=1)),
        vol.Required("line"): vol.All(str, vol.Length(max=MAX_LINE)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_send(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    found = hass.data.setdefault(_LINKS, _Links()).open.get((connection, msg["link"]))
    if found is None:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "unknown_link")
        return
    target, link = found
    if not may_send(msg["line"]):
        refused = audit.record(
            audit.REFUSED,
            "board.send",
            ACTIVE.value,
            _caller(connection, msg),
            device=target,
            detail=ERR_NOT_ALLOWED,
        )
        _on_record(hass, refused)
        connection.send_error(msg["id"], ERR_REFUSED, ERR_NOT_ALLOWED)
        return
    try:
        await link.async_send(msg["line"])
    except Exception as exc:
        _LOGGER.debug("a board could not be written to (%s)", type(exc).__name__)
        connection.send_error(msg["id"], ERR_UNREACHABLE, "send_failed")
        return
    connection.send_result(msg["id"], {"sent": True})


@callback
def async_register(hass: HomeAssistant) -> None:
    """Register the commands (idempotent; Home Assistant keeps the last)."""
    websocket_api.async_register_command(hass, ws_open)
    websocket_api.async_register_command(hass, ws_send)
