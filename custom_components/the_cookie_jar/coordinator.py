"""Connection runtime for one Biscuit, over Home Assistant's Bluetooth stack.

Crucially this does NOT require a Bluetooth adapter on the Home Assistant host:
``async_ble_device_from_address`` + ``establish_connection`` route the GATT
connection over the best available path, including an **ESPHome Bluetooth Proxy**
node with active connections. Proxy-only deployments are first-class.

Parsing, data minimisation, command policy and the bounded reassembly of
notifications into lines are the project's shared, unit-tested core (vendored
under ./core/). This module is the HA/Bluetooth glue.

Everything a Biscuit sends is untrusted input that arrives on Home Assistant's
event loop, so the notify path does a bounded amount of work per notification:
line length is capped, entity updates are coalesced, the reply to a time
request is rate limited, and a line that cannot be processed is counted
instead of aborting the batch.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from homeassistant.components import bluetooth
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_call_later

from .capture import CaptureSession
from .capture_buffer import RX, TX
from .const import (
    ANSWER_WITHIN_SECONDS,
    CMD_CHAR,
    DEFAULT_MIN_RSSI,
    DIS_FIRMWARE_CHAR,
    DIS_SERIAL_CHAR,
    DIS_SOFTWARE_CHAR,
    DOMAIN,
    LINE_ERROR_LOG_INTERVAL_SECONDS,
    RSP_CHAR,
    SETTINGS_CHAR,
    STALE_AFTER_SECONDS,
    STATUS_CHAR,
    UPDATE_COOLDOWN_SECONDS,
)
from .core.heard import HeardTable
from .core.identity import MIN_KEY_BYTES, MacMode, device_words, pseudonymise
from .core.onboarding import extract_firmware, extract_serial
from .core.parser import (
    BISCUIT_ERROR,
    BISCUIT_REFUSED,
    APObservation,
    BTObservation,
    Detection,
    DisconnectObservation,
    ErrorFrame,
    FrameCounts,
    ProbeObservation,
    RspFrame,
    STAObservation,
    TimeRequest,
    parse_line,
)
from .core.scan_state import ScanState
from .core.stream import TIME_SYNC_MIN_INTERVAL, LineAssembler, MinInterval

_LOGGER = logging.getLogger(__name__)


class Reachability(StrEnum):
    """How Home Assistant's Bluetooth stack currently hears one Biscuit."""

    CONNECTABLE = "connectable"  # a local adapter or an active proxy hears it
    PASSIVE_ONLY = "passive_only"  # heard, but only by scanners that cannot connect
    NOT_SEEN = "not_seen"  # no scanner hears it at all


class BiscuitUnreachableError(RuntimeError):
    """No scanner that can open a connection currently hears the Biscuit.

    Raised before any connection is attempted, so it is told apart from a
    connection that was tried and failed: the two have different remedies.
    ``reachability`` says which case it is and ``scanners`` names the passive
    scanners that do hear the device, for the log and the diagnostics.
    """

    def __init__(self, address: str, reachability: Reachability, scanners: tuple[str, ...]) -> None:
        self.address = address
        self.reachability = reachability
        self.scanners = scanners
        if reachability is Reachability.PASSIVE_ONLY:
            heard_by = ", ".join(scanners) or "a passive scanner"
            detail = (
                f"it is heard only by scanners that cannot open connections ({heard_by}); "
                "enable active connections on a Bluetooth proxy in range "
                "(ESPHome `bluetooth_proxy: active: true`) or add a Bluetooth adapter"
            )
        else:
            detail = "no Bluetooth adapter or proxy currently hears it"
        super().__init__(f"{address} is not reachable: {detail}")


def _scanner_label(scanner: object) -> str:
    """A scanner's name, else its source address, for logs and diagnostics."""
    return str(getattr(scanner, "name", None) or getattr(scanner, "source", "") or "unknown")


@callback
def _async_connectable_device(hass: HomeAssistant, address: str):
    """The device handle to connect through, or raise saying why there is none.

    Home Assistant marks every advertisement with whether the scanner that
    received it can open connections. An ESPHome proxy without active
    connections (``bluetooth_proxy: active: false``), or any advertisement-only
    proxy, forwards advertisements but offers no connection path: the Biscuit
    shows up in Home Assistant and still cannot be connected to. That case is
    reported as ``PASSIVE_ONLY`` with the scanners that hear the device, and a
    device nothing hears as ``NOT_SEEN``.
    """
    ble_device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if ble_device is not None:
        return ble_device
    if bluetooth.async_ble_device_from_address(hass, address, connectable=False) is None:
        raise BiscuitUnreachableError(address, Reachability.NOT_SEEN, ())
    try:
        devices = bluetooth.async_scanner_devices_by_address(hass, address, connectable=False)
    except Exception:  # naming the scanners is best-effort
        devices = []
    raise BiscuitUnreachableError(
        address, Reachability.PASSIVE_ONLY, tuple(_scanner_label(d.scanner) for d in devices)
    )


@dataclass
class DeviceProbe:
    """What a connect-time probe could read from a Biscuit over GATT.

    Either field may be None if the device does not expose it (e.g. a DIY unit
    with no provisioned serial). Onboarding decides what to do with that.
    """

    serial: str | None = None
    firmware: str | None = None


async def _read_text(client, char: str) -> str | None:
    try:
        raw = await client.read_gatt_char(char)
    except Exception:  # characteristic may be absent
        return None
    text = bytes(raw).decode("utf-8", "replace").strip()
    return text or None


async def async_probe_device(hass: HomeAssistant, address: str) -> DeviceProbe:
    """Connect to a Biscuit once and read the serial and firmware it exposes.

    Used by claim-based onboarding to verify what the user entered. Raises
    BiscuitUnreachableError, before connecting, when no scanner that can open a
    connection hears the device; any other exception is a connection that was
    attempted and failed. Otherwise returns a DeviceProbe whose fields are None
    when the device exposes nothing — the caller fails closed on a missing
    required factor.

    Source order: the standard Device Information Service first (Firmware
    Revision 0x2A26, Serial Number 0x2A25), then the documented Status ("JSON
    health") and Settings ("JSON config") characteristics. Static analysis of
    the vendor images (WROOM v1.7.0 and the single-MCU C5 v1.7.52) shows the
    firmware registering service 0x180A with those characteristics and its own
    version string, and shows no firmware or serial key in the Status JSON, so
    a key guessed out of that JSON (a config "version", say) must not win over
    the standard slot. Not yet confirmed by a completed claim on hardware
    (see docs/onboarding.md).
    """
    from bleak_retry_connector import (
        BleakClientWithServiceCache,
        establish_connection,
    )

    ble_device = _async_connectable_device(hass, address)
    client = await establish_connection(BleakClientWithServiceCache, ble_device, address)
    serial: str | None = None
    firmware: str | None = None
    try:
        # Standard Device Information Service first.
        serial = await _read_text(client, DIS_SERIAL_CHAR)
        firmware = await _read_text(client, DIS_FIRMWARE_CHAR) or await _read_text(
            client, DIS_SOFTWARE_CHAR
        )
        # The documented JSON characteristics as a fallback for each field.
        if serial is None or firmware is None:
            for char in (STATUS_CHAR, SETTINGS_CHAR):
                text = await _read_text(client, char)
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except (ValueError, TypeError):
                    continue
                serial = serial or extract_serial(obj)
                firmware = firmware or extract_firmware(obj)
    finally:
        try:
            await client.disconnect()
        except Exception as exc:  # best-effort cleanup
            _LOGGER.debug("disconnect after probe failed: %s", exc)
    return DeviceProbe(serial=serial, firmware=firmware)


class BiscuitConnection:
    """Owns the GATT connection to a single Biscuit and its live state."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        *,
        mac_mode: MacMode = MacMode.HASHED,
        mac_hash_key: bytes = b"",
        min_rssi: int = DEFAULT_MIN_RSSI,
    ) -> None:
        if mac_mode == MacMode.HASHED and len(mac_hash_key) < MIN_KEY_BYTES:
            # Fail at set-up, not once per observed device on the event loop.
            raise ValueError(f"hashed MAC mode needs a secret key of >= {MIN_KEY_BYTES} bytes")
        self.hass = hass
        self.address = address
        self.mac_mode = mac_mode
        self.mac_hash_key = mac_hash_key
        self.min_rssi = min_rssi

        self._client = None
        # Serialises connect and disconnect: a command and the set-up both
        # connecting, or an unload during a connect, must not leave a second
        # client holding the Biscuit's single central slot.
        self._connect_lock = asyncio.Lock()
        self._closed = False
        self._lines = LineAssembler()
        # Holds nothing until a Home Assistant administrator opens a bounded
        # window (ADR-0027). The app's capture_enabled option turns the app's
        # side on and off, not this one. Raw lines are held in memory only.
        self.capture = CaptureSession(hass)
        self._listeners: list[Callable[[], None]] = []
        # A scan produces many notifications a second; entities are written at
        # most once per cool-down (first one at once, the rest merged).
        self._update_debouncer = Debouncer(
            hass,
            _LOGGER,
            cooldown=UPDATE_COOLDOWN_SECONDS,
            immediate=True,
            function=self._notify_listeners,
        )
        self._time_sync_gate = MinInterval(TIME_SYNC_MIN_INTERVAL)
        self._line_error_log_gate = MinInterval(LINE_ERROR_LOG_INTERVAL_SECONDS)

        # live state surfaced to entities
        self.connected = False
        self.scan = ScanState()
        self.counts: Counter = Counter()
        # What it has heard lately, for the app's live list (ADR-0028). Memory
        # only, gone with this connection when the entry is unloaded.
        self.heard = HeardTable()
        self.last_bt: dict | None = None
        self.last_ap: dict | None = None
        # A code, for the entities. What the Biscuit said about it is for the
        # app's interface only (``problem``).
        self.last_error: str = ""
        self._said = ""

        # self-diagnostics / health (surfaced to HA device health)
        self.last_seen: float | None = None  # wall clock, for display only
        self._last_seen_monotonic: float | None = None  # for interval arithmetic
        self._last_sent_monotonic: float | None = None
        self._unanswered: CALLBACK_TYPE | None = None  # cancels ``_look_for_answer``
        self.connection_path: str = "unknown"  # "proxy" | "local" | "unknown"
        self.connection_source: str = ""  # scanner/proxy name
        # How the Bluetooth stack heard the Biscuit at the last connect attempt:
        # a Reachability value, or "unknown" before the first attempt.
        self.reachability: str = "unknown"
        self.connect_failures = 0
        self.line_errors = 0

    # -- entity update plumbing -----------------------------------------

    @callback
    def add_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(cb)

        def _remove() -> None:
            if cb in self._listeners:
                self._listeners.remove(cb)

        return _remove

    @callback
    def _notify_listeners(self) -> None:
        for cb in list(self._listeners):
            try:
                cb()
            except Exception:  # one faulty entity must not starve the others
                _LOGGER.exception("entity update for %s failed", self.address)

    # -- connection ------------------------------------------------------

    async def async_connect(self) -> None:
        async with self._connect_lock:
            await self._async_connect_locked()

    async def _async_connect_locked(self) -> None:
        from bleak_retry_connector import (
            BleakClientWithServiceCache,
            establish_connection,
        )

        if self._closed:
            # The connection that takes the place of this one would find the slot taken.
            raise RuntimeError(f"{self.address} is being set up anew")
        if self.connected and self._client is not None:
            return

        try:
            ble_device = _async_connectable_device(self.hass, self.address)
        except BiscuitUnreachableError as exc:
            self.connect_failures += 1
            self.reachability = exc.reachability.value
            raise
        self.reachability = Reachability.CONNECTABLE.value
        client = None
        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                self.address,
                disconnected_callback=self._on_disconnected,
            )
            # A Biscuit that rebooted has lost its clock: answer its first request.
            self._time_sync_gate.reset()
            self._client = client
            await client.start_notify(RSP_CHAR, self._on_notify)
        except Exception:
            self.connect_failures += 1
            self._client = None
            if client is not None:
                # The Biscuit accepts one central: a half-open client left
                # behind here would lock every other client out of it.
                await self._async_close(client)
            raise
        if self._client is not client:
            self.connect_failures += 1
            raise RuntimeError(f"{self.address} disconnected while subscribing")
        self.connected = True
        self.last_error = ""
        self._mark_seen()
        self._update_connection_path()
        self._notify_listeners()
        _LOGGER.info(
            "connected to Biscuit %s via %s",
            self.address,
            self.connection_source or self.connection_path,
        )

    @callback
    def _update_connection_path(self) -> None:
        """Best-effort: record which scanner reaches this Biscuit, and its kind.

        Lets a proxy-only deployment see *how* each Biscuit is reached, and which
        proxy/adapter, so a dropped node can be diagnosed. Kept best-effort and
        fail-safe: any failure here must never break the BLE link.
        """
        try:
            devices = bluetooth.async_scanner_devices_by_address(
                self.hass, self.address, connectable=True
            )
        except Exception:
            return
        if not devices:
            return
        scanner = devices[0].scanner
        self.connection_source = _scanner_label(scanner)
        # A local HCI adapter identifies as hciN; anything else reaching us is a
        # remote scanner (an ESPHome Bluetooth Proxy). Reported as best-effort.
        src = (getattr(scanner, "source", "") or "").lower()
        if src.startswith("hci"):
            self.connection_path = "local"
        elif src:
            self.connection_path = "proxy"
        else:
            self.connection_path = "unknown"

    async def _async_close(self, client) -> None:
        """Best-effort teardown of a client this connection no longer owns."""
        try:
            await client.stop_notify(RSP_CHAR)
        except Exception as exc:  # best-effort: link may already be gone
            _LOGGER.debug("stop_notify during disconnect failed: %s", exc)
        try:
            await client.disconnect()
        except Exception as exc:  # best-effort cleanup
            _LOGGER.debug("disconnect failed: %s", exc)

    @callback
    def _mark_disconnected(self) -> None:
        self.connected = False
        self.scan.lost()
        self._stop_waiting_for_answer()
        # A partial line from this link must not be joined to the next one.
        self._lines.reset()
        # Drop a merged update that is still owed; the state is written now.
        self._update_debouncer.async_cancel()
        self._notify_listeners()

    @callback
    def _on_disconnected(self, client) -> None:
        """The link dropped (device out of range, proxy restart, peer reset).

        Without this the connection kept reporting itself as up, and the next
        command failed on the dead client instead of reconnecting.
        """
        if client is not self._client:
            return  # a client we already let go of (deliberate disconnect)
        self._client = None
        self._mark_disconnected()
        _LOGGER.info("Biscuit %s disconnected", self.address)

    async def async_close(self) -> None:
        """Disconnect for good: also a command that is waiting now does not connect again."""
        self._closed = True
        await self.async_disconnect()

    async def async_disconnect(self) -> None:
        async with self._connect_lock:
            client, self._client = self._client, None
            if client is not None:
                await self._async_close(client)
            self._mark_disconnected()

    async def async_send(self, cmd: str, *, shown: str | None = None) -> None:
        """Write one command. ``shown`` is the same without a password that is in it."""
        if not self.connected or self._client is None:
            await self.async_connect()
        client = self._client
        if client is None:
            raise RuntimeError(f"{self.address} is not connected")
        # Recorded before the write: the Biscuit's answer can arrive while the
        # write is still being awaited, and a capture must show it after its
        # cause. The automatic time-sync reply does not come this way.
        self.capture.record(TX, cmd if shown is None else shown)
        self.last_error = ""  # it was about an earlier command
        self.scan.writing(cmd)
        await client.write_gatt_char(CMD_CHAR, cmd.encode("utf-8"), response=False)
        if client is not self._client:
            return  # the link was lost meanwhile
        self._last_sent_monotonic = time.monotonic()
        self._stop_waiting_for_answer()
        self._unanswered = async_call_later(self.hass, ANSWER_WITHIN_SECONDS, self._look_for_answer)

    @callback
    def _look_for_answer(self, _now: datetime.datetime) -> None:
        """The time to answer a command is over: ``is_available`` may say something else now.

        Nothing else would tell the entities: a Biscuit that is silent sends no
        notification. One that was heard shortly before the command is given up
        on later, so this looks again then.
        """
        self._unanswered = None
        seen, sent = self._last_seen_monotonic, self._last_sent_monotonic
        if self.is_available() and seen is not None and sent is not None and seen < sent:
            left = STALE_AFTER_SECONDS - (time.monotonic() - seen)
            self._unanswered = async_call_later(self.hass, left, self._look_for_answer)
        self._notify_listeners()

    @callback
    def _stop_waiting_for_answer(self) -> None:
        if self._unanswered is not None:
            self._unanswered()
            self._unanswered = None

    # -- notify handling -------------------------------------------------

    def _mark_seen(self) -> None:
        self.last_seen = time.time()
        self._last_seen_monotonic = time.monotonic()

    def _on_notify(self, _char, data: bytearray) -> None:
        """One BLE notification. Runs on the event loop: keep the work bounded."""
        if self._client is None:
            return  # a late notification from a client already torn down
        self._mark_seen()
        for line in self._lines.feed(data):
            # Tap the assembled line before the parser, so a line the parser
            # rejects is still captured (the whole point of a raw capture).
            self.capture.record(RX, line)
            try:
                self._handle_line(line)
            except Exception as exc:  # one bad line must not abort the batch
                self._note_line_error(exc)
        self._update_debouncer.async_schedule_call()

    def _note_line_error(self, exc: Exception) -> None:
        """Count a line that could not be processed; log at a bounded rate.

        The line itself is untrusted and may hold personal data, so only the
        exception type is logged.
        """
        self.line_errors += 1
        if self._line_error_log_gate.allow(time.monotonic()):
            _LOGGER.warning(
                "could not process a line from %s (%s); %d so far",
                self.address,
                type(exc).__name__,
                self.line_errors,
            )

    def _handle_line(self, line: str) -> None:
        result = parse_line(line)
        if isinstance(result, BTObservation):
            if result.rssi < self.min_rssi:
                return
            display_id = self._shown_id(result.mac)
            self.counts["bt"] += 1
            self.heard.bluetooth(
                result, display_id, looked_for=self.scan.looked_for(result.dev_type)
            )
            self.last_bt = {
                "id": display_id,
                "name": result.name,
                "rssi": result.rssi,
                "type": result.dev_type,
            }
        elif isinstance(result, APObservation):
            self.counts["ap"] += 1
            self.heard.access_point(result)
            self.last_ap = {
                "ssid": result.ssid,
                "bssid": result.bssid,
                "channel": result.channel,
                "band": result.band,
                "rssi": result.rssi,
                "security": result.security,
            }
        elif isinstance(result, STAObservation):
            if result.rssi is not None and result.rssi < self.min_rssi:
                return
            self.counts["sta"] += 1
            if result.mac:
                self.heard.station(result, self._shown_id(result.mac))
        elif isinstance(result, ProbeObservation | DisconnectObservation | Detection):
            self._note_live_only(result)
        elif isinstance(result, FrameCounts):
            self.heard.count_frames(result)
        elif isinstance(result, RspFrame):
            if result.refusal is not None:
                self._biscuit_says(BISCUIT_REFUSED, result.refusal)
                self.scan.rejected(result)
        elif isinstance(result, ErrorFrame):
            self._biscuit_says(BISCUIT_ERROR, result.error)
        elif isinstance(result, TimeRequest) and self._time_sync_gate.allow(time.monotonic()):
            # One answer is enough. Every request used to start a task and a
            # GATT write, so a device repeating the line could queue them
            # without bound.
            self.hass.async_create_task(
                self._send_time_sync(), name=f"{DOMAIN} time sync {self.address}"
            )

    def _biscuit_says(self, code: str, text: str) -> None:
        # Its text can name a network or a device, and the recorder keeps what
        # an entity shows.
        self._said = device_words(text)
        self.last_error = code

    @property
    def problem(self) -> str:
        """What went wrong last, in the Biscuit's words where it said so, or as a code."""
        said = self.last_error in (BISCUIT_REFUSED, BISCUIT_ERROR) and self._said
        return said or self.last_error

    def _shown_id(self, mac: str) -> str:
        return pseudonymise(mac, self.mac_mode, self.mac_hash_key)

    def _note_live_only(self, obs: ProbeObservation | DisconnectObservation | Detection) -> None:
        """What the app's live list shows and no entity does."""
        if obs.rssi is not None and obs.rssi < self.min_rssi:
            return
        if isinstance(obs, ProbeObservation):
            self.heard.probe(obs, self._shown_id(obs.mac))
        elif isinstance(obs, DisconnectObservation):
            self.heard.disconnect(obs, obs.shown_id(self._shown_id))
        else:
            self.heard.detection(obs, obs.shown_id(self._shown_id))

    async def _send_time_sync(self) -> None:
        now = datetime.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        iso = now[:-2] + ":" + now[-2:]
        # Written only to the live link. Going through async_send would
        # reconnect, and a reply still queued when the entry is unloaded
        # would then re-open a connection that nothing owns.
        client = self._client
        if client is None or not self.connected:
            return
        try:
            await client.write_gatt_char(CMD_CHAR, f"TIME:SYNC:{iso}:".encode(), response=False)
        except Exception as exc:  # time sync is best-effort, not fatal
            _LOGGER.debug("time sync send failed: %s", exc)

    def set_scan_state(self, state: str, kind: str = "") -> None:
        self.scan.written(state, kind)
        if not self.connected:  # the link was lost while the command went out
            self.scan.lost()
        self._notify_listeners()

    # -- health / self-diagnostics --------------------------------------

    def seconds_since_seen(self) -> float | None:
        """Seconds since any data was last received, or None if never.

        Measured on the monotonic clock: a wall-clock step (NTP correction,
        manual change) must not make a live Biscuit look stale or a dead one
        look fresh.
        """
        if self._last_seen_monotonic is None:
            return None
        return max(0.0, time.monotonic() - self._last_seen_monotonic)

    def is_available(self) -> bool:
        """Health signal for HA: connected and seen within the stale window.

        A proxy-only deployment uses this to tell when a Biscuit has dropped even
        though the integration is still loaded. A Biscuit whose scan finds
        nothing is silent: one that has just been sent a command is given the
        time to answer it.
        """
        if not self.connected:
            return False
        sent = self._last_sent_monotonic
        if sent is not None and time.monotonic() - sent < ANSWER_WITHIN_SECONDS:
            return True
        since = self.seconds_since_seen()  # never None once connected
        return since is not None and since < STALE_AFTER_SECONDS

    def health_snapshot(self) -> dict:
        since = self.seconds_since_seen()
        return {
            "connected": self.connected,
            "available": self.is_available(),
            "connection_path": self.connection_path,
            "connection_source": self.connection_source,
            "reachability": self.reachability,
            "seconds_since_seen": round(since, 1) if since is not None else None,
            "connect_failures": self.connect_failures,
            "scan_state": self.scan.key,
            "counts": dict(self.counts),
            "last_error": self.last_error,
            "dropped_lines": self._lines.dropped_lines,
            "line_errors": self.line_errors,
        }
