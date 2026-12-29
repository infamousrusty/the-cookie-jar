"""Async orchestrator: BLE transport <-> MQTT <-> commands <-> web UI.

Holds the live state of one bridge instance (discovered Biscuit devices, the
currently connected device, scan state, observation counts) and drives it from
two command sources that feed one queue:

  * Home Assistant, via the MQTT ``cmd`` topic.
  * The add-on web UI (device list / select / manage), via submit_command().

Both go through the same validated command planner (commands.plan), so nothing
unvalidated is executed. MQTT, where the sender is not known, carries only what is
for everyone (ADR-0036).

Because a Biscuit allows only ONE BLE central at a time, this runner owns at
most one connection and switches it on a ``connect`` command.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from . import audit
from .acceptance import AcceptanceLedger
from .audit import Caller
from .ble_transport import (
    HOST_CODES,
    LINK_LOST,
    NO_ADAPTER,
    BiscuitBleClient,
    BluetoothError,
    DiscoveredDevice,
    discover,
)
from .catalogue import INDEX, STOP_COMMANDS
from .commands import OTHER_BISCUIT, CommandError, catalogue_entry, normalised, plan
from .config import BridgeConfig
from .health import READ_SECONDS, read_health
from .heard import EXPIRE_EVERY_SECONDS, HeardTable
from .identity import device_words
from .link import RELEASE_SECONDS, LinkKeeper, RememberedLink
from .loops import Loops, being_cancelled
from .mqtt_publisher import NOT_AN_OBJECT, MqttPublisher
from .parser import (
    BISCUIT_ERROR,
    BISCUIT_REFUSED,
    ErrorFrame,
    FrameCounts,
    RspFrame,
    StatusFrame,
    Telemetry,
    TimeRequest,
    Unknown,
    parse_line,
)
from .preflight import Finding
from .receiver_entities import ReceiverMonitor, StatusSource
from .receiver_senders import Senders
from .scan_state import ELSEWHERE, ScanState
from .sighting import OBSERVATIONS, Observation, Policy, sighting
from .stops import MAY_STILL_RUN, STOP_LIMIT, STOP_NOT_CONFIRMED, OwedStops
from .stream import TIME_SYNC_MIN_INTERVAL, MinInterval

log = logging.getLogger("biscuit_bridge.runner")

# Who a command comes from. Over MQTT the sender is whoever could publish to
# the command topic; from the interface it is a user ingress authenticated
# (or, standalone, a process on this machine), whose id the interface adds.
OVER_MQTT = Caller(audit.MQTT)
FROM_INTERFACE = Caller(audit.INTERFACE)
# The error an attack command sent over MQTT gets, on every profile.
ATTACK_NOT_OVER_MQTT = "attack_not_accepted_over_mqtt"
# The same for any other command that is not for everyone (ADR-0036).
NOT_OVER_MQTT = "not_accepted_over_mqtt"
# The error a command gets when the bridge itself is at fault. The exception's
# text stays in the local log: it is not for whoever sent the command.
INTERNAL_ERROR = "internal_error"
# Why a release is refused: the app would not take the Biscuit back.
RECONNECT_IS_OFF = "reconnect_is_off"
# How ``last_error`` begins when it is about a search, not about a command or
# the connected Biscuit. The Devices view reads it (``localProblem``).
DISCOVER_FAILED = "discover: "

# Set-up finding: this host has no Bluetooth the BLE transport can use.
BLUETOOTH_NOT_USABLE = "BLE-01"
# Discovery that keeps failing is retried less and less often, up to this.
DISCOVERY_BACKOFF_MAX = 900.0

# A search that fails after one that worked is repeated after this long, and only a
# second failure counts. Another program on the host (Home Assistant, for one) may
# reset the adapter at any time, and a search under way then ends with an error.
DISCOVERY_RETRY_SECONDS = 10.0
# How often such interruptions are written to the log, as one line with their number.
INTERRUPTIONS_LOGGED_EVERY = 86400.0

# How long letting go of the Biscuit may take when the app stops, after the stop that
# comes first (``stops.STOP_LIMIT``). A call to the host's Bluetooth service has no time
# limit of its own, and BlueZ takes two seconds for an ordinary disconnection. The
# image's init gives both together the time that addon/Dockerfile sets.
RELEASE_TIMEOUT = 2.5


def _bluetooth_finding(code: str) -> Finding:
    """What to do about a host whose Bluetooth the BLE transport cannot use.

    Checked again by itself: the next discovery that works clears it.
    """
    if code == NO_ADAPTER:
        problem = "this host has no Bluetooth adapter the app can use"
    else:  # BLUETOOTH_UNAVAILABLE
        problem = (
            "Bluetooth on this host cannot be used: the Bluetooth service (BlueZ) is not "
            "running, the adapter is switched off, or the system D-Bus cannot be reached"
        )
    return Finding(
        BLUETOOTH_NOT_USABLE,
        problem,
        "Give the host a working Bluetooth adapter (on a virtual machine, pass a USB "
        "Bluetooth adapter through to it). A Biscuit in range of an ESPHome Bluetooth "
        "proxy needs none: it is used through Home Assistant. This is checked again by "
        "itself",
        rechecked=True,
    )


def _log_time_sync_failure(future: Future) -> None:
    """Time sync is best-effort, but a failure should not vanish unseen."""
    if future.cancelled():
        return
    exc = future.exception()
    if exc is not None:
        log.debug("time sync reply failed: %s", exc)


def _command_name(payload: object) -> str:
    """The command's name for a log line: a known word or "a"."""
    command = payload.get("command") if isinstance(payload, dict) else None
    name = command.strip().lower() if isinstance(command, str) else ""
    return name if name.isidentifier() and len(name) <= 32 else "a"


class _Interruptions:
    """Searches that failed once between two that worked: counted, and logged once a day."""

    def __init__(self) -> None:
        self._count = 0
        self._logged_at: float | None = None

    def add(self, cause: str, detail: str) -> None:
        self._count += 1
        now = time.monotonic()
        if self._logged_at is not None and now - self._logged_at < INTERRUPTIONS_LOGGED_EVERY:
            log.debug("a Bluetooth search was interrupted (%s: %s)", cause, detail)
            return
        log.info(
            "a Bluetooth search was interrupted (%s: %s) and is repeated at once; "
            "%d since the last such line, and the next one is a day away at the earliest",
            cause,
            detail,
            self._count,
        )
        self._count = 0
        self._logged_at = now


class Runner:
    def __init__(
        self,
        cfg: BridgeConfig,
        pub: MqttPublisher,
        *,
        receiver_status: StatusSource | None = None,
        host_findings: tuple[Finding, ...] = (),
    ):
        self.cfg = cfg
        self.pub = pub
        # What is wrong with the system itself (HOST-*), known at the start.
        self._host_findings = host_findings
        # The upload receiver's counters as Home Assistant entities; only when
        # the receiver is switched on (see receiver_entities).
        announced = cfg.receiver.announced
        self._senders = Senders(Path(announced), pub) if announced else None
        self._receiver = (
            ReceiverMonitor(receiver_status, pub, senders=self._senders)
            if receiver_status is not None
            else None
        )
        # Each command with who it comes from, what may still stand against it
        # when its turn comes (``carry_out``) and, when somebody waits for its
        # outcome, the future that gets it.
        self._queue: asyncio.Queue[
            tuple[dict, Caller, Callable[[], str] | None, asyncio.Future[str] | None]
        ] = asyncio.Queue()
        # Those outcomes that somebody waits for now.
        self._awaited: set[asyncio.Future[str]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ble: BiscuitBleClient | None = None
        self._stop = asyncio.Event()
        self._loops = Loops(self._stop)
        self._also: list[tuple[str, Callable[[], Awaitable[None]]]] = []
        # The search for Biscuits now running, and the one a command asked for
        # (see _search and _search_on_request); None when there is none.
        self._searching: asyncio.Task[None] | None = None
        self._requested_search: asyncio.Task[str] | None = None
        # First-run legal interlock: the immutable acceptance ledger.
        self._legal = AcceptanceLedger(cfg.legal.acceptance_log)
        self._audit = audit.AuditLog(cfg.attacks.audit_log, log)

        # live state (surfaced to the web UI and MQTT)
        self.devices: list[DiscoveredDevice] = []
        self.connected: str = ""
        # What the connected Biscuit said about itself when it came back (health.py).
        self.health: dict[str, str] = {}
        self.scan = ScanState()
        self.stops = OwedStops()  # for one Biscuit, also while it has no link
        self._stops_for = ""
        self.link = LinkKeeper(
            self._reopen,
            self._link_changed,
            remembered=RememberedLink(cfg.ble.link_state),
            restore=cfg.ble.auto_reconnect,
        )
        # The last link ended by itself, and nobody has asked for another since.
        self._was_lost = False
        # A search and a connect (which begins with one) take turns: BlueZ
        # refuses the second search of a program with "in progress".
        self._radio = asyncio.Lock()
        self.min_rssi: int = cfg.privacy.min_rssi
        self.counts = {"bt": 0, "ap": 0, "sta": 0}
        # What the Biscuit on this transport has heard lately, for the live
        # list (ADR-0028). Memory only. Filled from the serial reader's thread
        # or this loop, read from this loop.
        self.heard = HeardTable()
        self.heard_from: str = ""  # the address of the Biscuit it is about
        # A code of this app, for MQTT and the log. What the Biscuit said about it
        # is for the interface only (``problem``).
        self.last_error: str = ""
        self._said = ""
        # Set while this host's Bluetooth cannot be used (BLE-01).
        self._bluetooth_finding: Finding | None = None
        # A device can ask for the time as often as it likes; answer sparingly.
        self._time_sync_gate = MinInterval(TIME_SYNC_MIN_INTERVAL)

    # -- command intake --------------------------------------------------

    def enqueue_threadsafe(self, payload: dict) -> None:
        """Called from the paho MQTT thread; hand the command to the loop."""
        if self._loop is not None:
            self._loop.call_soon_threadsafe(
                self._queue.put_nowait, (payload, OVER_MQTT, None, None)
            )

    async def submit_command(
        self,
        payload: dict,
        caller: Caller = FROM_INTERFACE,
        *,
        objection: Callable[[], str] | None = None,
    ) -> None:
        """Called from the web UI (same loop). ``objection`` as for ``carry_out``.

        Nobody waits for the outcome, so an objection becomes ``last_error``.
        """
        await self._queue.put((payload, caller, objection, None))

    async def carry_out(
        self,
        payload: dict,
        caller: Caller = FROM_INTERFACE,
        *,
        objection: Callable[[], str] | None = None,
    ) -> str:
        """Like ``submit_command``, and wait for the outcome: an error code, or "".

        ``objection`` is asked when the turn of the command comes, which can be
        after a connect or a Stop that waited before it. The command is refused
        with the code it gives, "" being none. A caller that stops waiting
        before that takes the command back. When the bridge ends, the outcome is
        ``LINK_LOST``, at once: the end waits for whoever waits here.
        """
        if self._stop.is_set():
            return LINK_LOST
        outcome: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._awaited.add(outcome)
        try:
            await self._queue.put((payload, caller, objection, outcome))
            return await outcome
        finally:
            self._awaited.discard(outcome)

    def doing(self) -> dict[str, Any]:
        """What the connected Biscuit was last told to do (``scan_state``)."""
        told: str | None = None
        if self._was_lost and not self.scan.told:
            # Also once it is restored: over this link nobody has told it anything.
            told = LINK_LOST
        elif self.connected:
            # Somebody has connected to it since, or to another: that is told too.
            told = self.scan.told or ELSEWHERE
        return {
            "connected": bool(self.connected),
            "scan_state": self.scan.key,
            "scan_known": self.scan.known,
            "scan_told": told,
        }

    @property
    def problem(self) -> str:
        """What went wrong last, in the Biscuit's words where it said so, or as a code."""
        said = self.last_error in (BISCUIT_REFUSED, BISCUIT_ERROR) and self._said
        return said or self.last_error

    def state_snapshot(self) -> dict:
        return {
            "node_id": self.cfg.node.node_id,
            "name": self.cfg.node.name,
            "transport": self.cfg.transport,
            "devices": [d.as_dict() for d in self.devices],
            "connected": self.connected,
            "link": {
                "state": self.link.state.value,
                # The Biscuit that is, or should be, connected.
                "address": self.link.address,
                "released_for": round(self.link.released_for),
                "restores": self.cfg.ble.auto_reconnect,
            },
            "health": dict(self.health),
            "scan_state": self.scan.key,
            "min_rssi": self.min_rssi,
            "counts": dict(self.counts),
            "mqtt_connected": self.pub.is_connected,
            # Which profile reaches the broker and how well it is protected
            # ("" until an announced broker has been read).
            "connection": {
                "profile": self.pub.profile,
                "tier": self.pub.tier,
                "shared_account": self.pub.shared_account,
            },
            # What stops the broker connection (MQTT-*, preflight.py) or the
            # Bluetooth transport (BLE-01), what is wrong with the system
            # itself (HOST-01, ha_setup.py), that a part of the bridge had to
            # be started again (APP-01), and that the receiver's data is from a
            # newer release (STO-05), each with its fix; empty when all is well.
            "setup": [finding.as_dict() for finding in self._findings()],
            "last_error": self.last_error,
            "attacks_enabled": self.cfg.attacks.enabled,
            "legal_region": self.cfg.legal.region,
            "terms_accepted": (
                self._legal.is_accepted(self.cfg.node.node_id, self.cfg.legal.region)
                if self.cfg.legal.require_acceptance
                else True
            ),
        }

    def _findings(self) -> tuple[Finding, ...]:
        own = tuple(f for f in (self._bluetooth_finding, self._loops.finding()) if f is not None)
        receiver = self._receiver.findings if self._receiver is not None else ()
        return self._host_findings + tuple(self.pub.findings) + own + receiver

    def _bluetooth_failed(self, exc: BluetoothError) -> None:
        """Record a Bluetooth failure that is about this host, once."""
        if not exc.about_host:
            return
        finding = _bluetooth_finding(exc.code)
        if finding != self._bluetooth_finding:
            self._bluetooth_finding = finding
            log.warning("set-up needed %s", finding.line())

    def _bluetooth_works(self) -> None:
        if self._bluetooth_finding is not None:
            self._bluetooth_finding = None
            log.info("Bluetooth is usable again; set-up finding %s cleared", BLUETOOTH_NOT_USABLE)

    def _search_worked(self) -> None:
        """Take back what an earlier failed search said: it no longer holds."""
        self._bluetooth_works()
        if self.last_error.startswith(DISCOVER_FAILED) or self.last_error in HOST_CODES:
            self.last_error = ""

    # -- lifecycle -------------------------------------------------------

    def look_after(self, name: str, loop: Callable[[], Awaitable[None]]) -> None:
        """Keep a loop of another part of the app running too, from ``run`` on."""
        self._also.append((name, loop))

    async def run(self) -> int:
        """Run until asked to stop. Returns the process's exit code."""
        self._loop = asyncio.get_running_loop()
        self.pub.set_command_handler(self.enqueue_threadsafe)
        self.pub.set_connected_handler(self._resync_threadsafe)
        # Returns at once. A broker that is not there yet (or not any more) is
        # retried in the background; BLE control and the web UI do not wait.
        self.pub.connect()

        tasks = [
            asyncio.create_task(
                self._loops.keep("carrying out commands", self._command_loop, essential=True)
            ),
            asyncio.create_task(
                self._loops.keep("clearing old entries from the live list", self._forget_loop)
            ),
            *(asyncio.create_task(self._loops.keep(name, loop)) for name, loop in self._also),
        ]
        if self._receiver is not None:
            tasks.append(
                asyncio.create_task(
                    self._loops.keep("reading the upload receiver's counters", self._receiver.run)
                )
            )
        if self.cfg.transport == "ble":
            tasks.append(
                asyncio.create_task(
                    self._loops.keep("looking for Biscuits in range", self._discovery_loop)
                )
            )
            tasks.append(
                asyncio.create_task(
                    self._loops.keep("keeping the link to the Biscuit", self.link.run)
                )
            )
            self.link.start(self.cfg.ble.auto_connect)
        await self._stop.wait()
        for t in (*tasks, self._requested_search, self._searching):
            if t is not None:
                t.cancel()
        for outcome in self._awaited:
            if not outcome.done():
                outcome.set_result(LINK_LOST)
        await self._teardown()
        return self._loops.exit_code

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)

    def _resync_threadsafe(self) -> None:
        """Called from the paho MQTT thread each time the broker accepts us."""
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._publish_state)

    def _publish_state(self) -> None:
        """Publish the retained state in full.

        Nothing is queued while the broker is away, so whatever changed in the
        meantime (devices in range, the connected device, the scan state) is
        stated again on every connect instead of being left as it last was.
        """
        self.pub.publish_devices([d.as_dict() for d in self.devices])
        self.pub.publish_connected(self.connected)
        self.pub.publish_link(self.link.state.value)
        self.pub.publish_scan_state(self.scan.key)
        if self._receiver is not None:
            self._receiver.restate()
        elif self._senders is not None:
            # There is no receiver any more: what it had announced is taken back.
            self._senders.show_none()

    async def _teardown(self) -> None:
        """Let go of the Biscuit, then of the broker. Neither may hold up the end."""
        try:
            async with asyncio.timeout(STOP_LIMIT + RELEASE_TIMEOUT):
                await self.link.close()
                await self._stop_what_runs()
                if self._ble is not None:
                    await self._ble.disconnect()
        except Exception as exc:
            log.warning("the Biscuit was not released cleanly: %r", exc)
        finally:
            self.pub.disconnect()

    # -- loops -----------------------------------------------------------

    async def _forget_loop(self) -> None:
        """Drop what was heard too long ago, also when nothing is heard or read any more."""
        while True:
            await asyncio.sleep(EXPIRE_EVERY_SECONDS)
            self.heard.expire()

    async def _search(self) -> None:
        """Look for Biscuits in range once; raises what ``discover`` raises.

        There is one search at a time: whoever asks while one is running
        shares it and its outcome, so asking repeatedly costs nothing.
        """
        if self._searching is None or self._searching.done():
            self._searching = asyncio.create_task(self._look())
        # Shielded: one caller going away must not end it for the others.
        await asyncio.shield(self._searching)

    async def _look(self) -> None:
        async with self._radio:
            self.devices = await discover(self.cfg.ble.discover_timeout)
        self.link.searched([d.address for d in self.devices])
        self._search_worked()
        self.pub.publish_devices([d.as_dict() for d in self.devices])

    def _search_on_request(self) -> None:
        """Start the search a ``discover`` command asks for, beside the queue.

        A search takes seconds. Run in the queue, it would hold up every
        command behind it, and one of those can be a Stop. A second request
        while the first is under way is answered by the first.
        """
        if self._requested_search is not None and not self._requested_search.done():
            return

        async def search() -> None:
            await self._search()
            self._reply({"command": "discover"}, ok=True, extra={"count": len(self.devices)})

        self._requested_search = asyncio.create_task(self._attempt({"command": "discover"}, search))

    async def _discovery_loop(self) -> None:
        """Look for Biscuits in range, every ``discover_interval`` seconds.

        One failure after a search that worked is an interruption: it is counted
        and the search repeated soon, and it changes nothing that is shown. Any
        other failure is logged when it starts and when its cause changes, not on
        every round. While it lasts the interval doubles, up to
        ``DISCOVERY_BACKOFF_MAX``; the first round that works restores it.
        """
        interval = self.cfg.ble.discover_interval
        delay = interval
        failing = ""  # the cause last logged; "" while discovery works
        worked = False  # the search before this one worked
        interrupted = _Interruptions()
        while not self._stop.is_set():
            try:
                await self._search()
            except Exception as exc:  # a BLE fault must not end the loop
                known = exc if isinstance(exc, BluetoothError) else None
                cause = known.code if known else type(exc).__name__
                detail = known.detail if known else str(exc)
                if worked and known:
                    worked = False
                    interrupted.add(cause, detail)
                    await asyncio.sleep(min(interval, DISCOVERY_RETRY_SECONDS))
                    continue
                worked = False
                if known:
                    self._bluetooth_failed(known)
                self.last_error = DISCOVER_FAILED + cause
                delay = min(delay * 2, max(interval, DISCOVERY_BACKOFF_MAX))
                if cause != failing:
                    failing = cause
                    log.warning(
                        "Bluetooth discovery failed (%s: %s); trying again less often, "
                        "at most every %d s, and logging again only if the cause changes",
                        cause,
                        detail,
                        int(max(interval, DISCOVERY_BACKOFF_MAX)),
                    )
                else:
                    log.debug("Bluetooth discovery still failing (%s); next in %d s", cause, delay)
            else:
                worked = True
                if failing:
                    log.info("Bluetooth discovery works again")
                    failing = ""
                delay = interval
            await asyncio.sleep(delay)

    async def _command_loop(self) -> None:
        while not self._stop.is_set():
            payload, source, objection, outcome = await self._queue.get()
            if outcome is not None and outcome.done():
                # Nobody waits for it any more: it is no longer wanted.
                self._note_refused(payload, source, "withdrawn")
                continue
            error = INTERNAL_ERROR
            try:
                error = await self._attempt(payload, self._execute, payload, source, objection)
            except Exception:
                # Reporting the failure failed as well. The command is lost;
                # the ones behind it, which can be a Stop, are not.
                log.exception("a command could not be handled; going on with the next one")
            if outcome is not None and not outcome.done():
                outcome.set_result(error)

    async def _attempt(
        self, payload: dict, work: Callable[..., Awaitable[None]], *args: object
    ) -> str:
        """Do the work of one command; a failure becomes its reply, never an exception.

        Returns the error code it replied with, "" when it worked.
        """
        try:
            await work(*args)
        except CommandError as exc:
            self._reply(payload, ok=False, error=str(exc))
            return str(exc)
        except BluetoothError as exc:
            # Expected on a host without (working) Bluetooth, or a device
            # out of range: one line, no traceback. The reply carries the
            # code only; the library's text can hold a device address.
            self.last_error = exc.code
            self._bluetooth_failed(exc)
            self._reply(payload, ok=False, error=exc.code)
            log.warning("%s command failed: %s", _command_name(payload), exc)
            return exc.code
        except (Exception, asyncio.CancelledError) as exc:
            # A cancelled wait inside the command is a failure of the command.
            # Only the end of this task itself is passed on.
            if isinstance(exc, asyncio.CancelledError) and being_cancelled():
                raise
            self.last_error = INTERNAL_ERROR
            log.exception("%s command failed", _command_name(payload))
            self._reply(payload, ok=False, error=INTERNAL_ERROR)
            return INTERNAL_ERROR
        return ""

    # -- execution -------------------------------------------------------

    def _terms_accepted(self, payload: dict) -> bool:
        """Resolve the first-run legal interlock for a ``run`` command.

        Attacks are keyed to this node's identity. When the interlock is
        required (default), an attack is permitted only if a current, intact
        acceptance is on record for this node and region.
        """
        if not self.cfg.legal.require_acceptance:
            return True
        spec = catalogue_entry(payload)
        if spec is None or not spec.attack:
            return False  # not asked: only an attack needs it
        return self._legal.is_accepted(self.cfg.node.node_id, self.cfg.legal.region)

    def _refusal_over_mqtt(self, payload: dict, caller: Caller) -> str:
        """Why this command is not taken over MQTT; "" when it is, or came another way.

        MQTT carries what is for everyone: listening, and every stop (ADR-0036).
        The rest is taken from the bridge's own interface only, which ingress
        authenticates, on every connection profile (ADR-0014, rule 7). Over MQTT
        the sender is whoever could publish to this node's command topic, and
        the bridge cannot check what a broker allows: on the Mosquitto app every
        login is a superuser and no access list is applied (measured on the
        app's own image, scripts/addon_smoke.sh section 7), whichever profile or
        login the bridge itself uses. The confirmation carried in a command says
        nothing about who sent it.
        """
        spec = catalogue_entry(payload) if caller.source == audit.MQTT else None
        if spec is None or spec.for_everyone:
            return ""
        return ATTACK_NOT_OVER_MQTT if spec.attack else NOT_OVER_MQTT

    async def _execute(
        self,
        payload: dict,
        caller: Caller = FROM_INTERFACE,
        objection: Callable[[], str] | None = None,
    ) -> None:
        # Both doors let objects in only. Checked again before the gates below
        # read it, so that none of them has to think of anything else.
        if not isinstance(payload, dict):
            raise CommandError(NOT_AN_OBJECT)
        payload = normalised(payload)
        if objection is not None and (code := objection()):
            if code == OTHER_BISCUIT:
                self.last_error = code
            self._note_refused(payload, caller, code)
            raise CommandError(code)
        if code := self._refusal_over_mqtt(payload, caller):
            self._note_refused(payload, caller, code)
            log.warning(
                "refused a command received over MQTT: its sender is unknown, and "
                "this one is taken from the app's own interface only"
            )
            raise CommandError(code)
        try:
            p = plan(
                payload,
                attacks_enabled=self.cfg.attacks.enabled,
                terms_accepted=self._terms_accepted(payload),
            )
        except CommandError as exc:
            # A refused attack is on record too.
            self._note_refused(payload, caller, str(exc))
            raise
        if p.bucket == "local":
            return self._execute_local(p, payload)
        if p.bucket == "conn":
            return await self._execute_conn(p)
        if p.bucket in ("device", "attack"):
            return await self._execute_device(p, caller)

    def _execute_local(self, p, payload) -> None:
        if p.command == "set_min_rssi":
            self.min_rssi = p.args["value"]
            self._reply(payload, ok=True, extra={"value": self.min_rssi})
        elif p.command == "reannounce":
            self.pub._publish_discovery()
            self._reply(payload, ok=True)
        else:  # ping / get_status
            self._reply(payload, ok=True, extra={"state": self.state_snapshot()})

    async def _execute_conn(self, p) -> None:
        if p.command == "discover":
            self._search_on_request()
        elif p.command == "connect":
            # What was asked for first comes first. How that search ended has
            # been reported already.
            if self._requested_search is not None:
                await self._requested_search
            await self._connect(p.args["address"])
        elif p.command == "disconnect":
            await self._disconnect()
        elif p.command == "release":
            await self._release()

    async def _execute_device(self, p, caller: Caller) -> None:
        if self._ble is None or not self._ble.is_connected:
            if p.audit:
                self._on_record(audit.REFUSED, p.command, caller, detail="not_connected")
            raise CommandError("not_connected")
        ble, attempt = self._ble, None
        if p.audit:
            # Before it is sent, so that what the Biscuit was asked to do is known
            # whatever happens next.
            attempt = audit.of_command(
                audit.ATTEMPT, INDEX[p.command], caller, **self._here(), frame=p.shown
            )
            written = self.put_on_record(attempt)
            if p.is_attack and not await audit.on_record(written):
                self.put_on_record(audit.outcome(attempt, audit.FAILED, audit.AUDIT_UNAVAILABLE))
                self.last_error = audit.AUDIT_UNAVAILABLE
                raise CommandError(audit.AUDIT_UNAVAILABLE)
        self.last_error = ""  # it was about an earlier command
        self.scan.asked(by_app=caller.source != audit.MQTT)
        self.scan.writing(p.ble_command)
        self.stops.writing(p.ble_command)
        try:
            await ble.send(p.ble_command)
        except (Exception, asyncio.CancelledError) as exc:
            if attempt is not None:
                code = exc.code if isinstance(exc, BluetoothError) else INTERNAL_ERROR
                self.put_on_record(audit.outcome(attempt, audit.FAILED, code))
            raise
        if ble is self._ble:  # else the link was lost while the command went out
            self._update_scan_state(p)
        if attempt is not None:
            self.put_on_record(audit.outcome(attempt, audit.SENT))
        self._reply({"command": p.command}, ok=True, extra={"sent": p.shown, "attack": p.is_attack})

    def _update_scan_state(self, p) -> None:
        # Convenience commands carry their own names; catalogue "run" commands map
        # via INDEX. Any stop command returns to idle.
        if p.command == "stop_scan":
            return self._set_scan_state("idle")
        if p.command == "start_wifi_scan":
            return self._set_scan_state("wifi")
        if p.command == "start_bt_scan":
            return self._set_scan_state("bt")
        spec = INDEX.get(p.command)
        if spec is not None:
            stopped = spec.command in STOP_COMMANDS
            self._set_scan_state("idle" if stopped else spec.key, p.scan_type)

    def _note_refusal(self, answer: RspFrame) -> None:
        """The Biscuit has answered a command; what matters is when it rejects one."""
        self.stops.answered(answer)
        if answer.refusal is None:
            log.debug("the Biscuit answered a command")
            return
        self._biscuit_says(BISCUIT_REFUSED, answer.refusal)
        log.warning("the Biscuit refused a command")
        if self.scan.rejected(answer):
            self.pub.publish_scan_state(self.scan.key)

    def _biscuit_says(self, code: str, text: str) -> None:
        # Its text can name a network or a device: not for MQTT or the log.
        self._said = device_words(text)
        self.last_error = code

    async def _connect(self, address: str) -> None:
        if self.cfg.transport != "ble":
            raise CommandError("ble_transport_disabled")
        stopped = await self._disconnect()
        await self._open(address)
        # The same Biscuit can still be stopped, before it is told anything else.
        if not stopped and not (self.stops and await self._stop_what_runs()):
            self.last_error = STOP_NOT_CONFIRMED
        self._reply({"command": "connect"}, ok=True, extra={"address": address})

    async def _open(self, address: str) -> None:
        """Connect to a Biscuit, by a command or to restore a link."""

        def on_line(line: str) -> None:
            self._list_for(address)
            self._on_line(line)

        self.health = {}  # it was another link's, perhaps another Biscuit's
        client = BiscuitBleClient(address, on_line=on_line, on_lost=self._link_lost)
        async with self._radio:
            try:
                await client.connect()
            except BaseException as failed:
                # Release whatever the attempt opened; a half-open client is not kept.
                try:
                    await client.disconnect()
                except Exception as exc:
                    log.debug("cleanup after a failed connect: %s", exc)
                if isinstance(failed, BluetoothError):
                    self.last_error = failed.code
                    self._bluetooth_failed(failed)
                raise
        self._list_for(address)
        if address.upper() != self._stops_for.upper():
            self.stops.forget()  # they were for another one
            self._stops_for = address
        self._ble = client
        self._bluetooth_works()
        self.last_error = ""
        self.connected = address
        self.pub.publish_connected(address)
        self.link.up(address)

    async def _reopen(self, address: str) -> None:
        """Have a link back, and read what the Biscuit says about itself."""
        await self._open(address)
        client = self._ble
        if client is None:  # it ended in the same moment
            return
        try:
            async with asyncio.timeout(READ_SECONDS):
                told = read_health(await client.read_status())
        except (BluetoothError, TimeoutError) as exc:
            log.debug("the Biscuit's status could not be read: %s", exc)
            return
        if client is self._ble:
            self.health = told

    def _link_lost(self) -> None:
        """The connected Biscuit has gone, or has let go of the link."""
        self._gone()
        self._was_lost = True
        self.last_error = LINK_LOST
        self.link.lost()

    async def _release(self) -> None:
        """Let another program have the Biscuit for a while; the phone app, usually."""
        if not self.connected:
            raise CommandError("not_connected")
        if not self.cfg.ble.auto_reconnect:
            raise CommandError(RECONNECT_IS_OFF)
        address = self.connected
        # What it is doing goes on, and is for whoever takes it over (ADR-0037).
        self.stops.forget()
        await self._let_go()
        await self.link.release(address)
        self._reply({"command": "release"}, ok=True, extra={"seconds": round(RELEASE_SECONDS)})

    def _link_changed(self) -> None:
        self.pub.publish_link(self.link.state.value)

    def _list_for(self, address: str) -> None:
        """Start a new list unless it is this Biscuit's already.

        The list is of one Biscuit: what another heard is never mixed in. It is
        kept until this one answers, so an attempt that fails costs nothing.
        """
        if address.upper() != self.heard_from.upper():
            self.heard.clear()
            self.heard_from = address

    async def _disconnect(self) -> bool:
        """Let go of the Biscuit, and do not go back to it.

        What was started on it is stopped first (ADR-0047); whether it confirmed that.
        """
        await self.link.leave()
        stopped = await self._stop_what_runs()
        await self._let_go()
        if not stopped:
            self.last_error = STOP_NOT_CONFIRMED
        return stopped

    async def _stop_what_runs(self) -> bool:
        """Also when there is no link: then nothing can confirm it."""

        async def send(ble_command: str) -> None:
            if self._ble is None:
                raise BluetoothError(LINK_LOST, "")
            await self._ble.send(ble_command)

        if await self.stops.deliver(send):
            return True
        log.warning("%s", MAY_STILL_RUN)
        return False

    async def _let_go(self) -> None:
        if self._ble is not None:
            await self._ble.disconnect()
        self._gone()
        self._was_lost = False

    def _gone(self) -> None:
        self._ble = None
        self.stops.link_ended()
        self.connected = ""
        # It was about the link that has just ended (or the attempt before the
        # one now starting); kept, it would read as a problem with the next.
        self.last_error = ""
        # The next one may be another Biscuit.
        self.scan = ScanState()
        self.pub.publish_scan_state(self.scan.key)
        self.pub.publish_connected("")

    # -- line handling (from BLE notify or UART) -------------------------

    def _on_line(self, line: str) -> None:
        result = parse_line(line)
        if isinstance(result, OBSERVATIONS):
            self._note(result)
        elif isinstance(result, FrameCounts):
            self.heard.count_frames(result)
        elif isinstance(result, Telemetry):
            self.pub.publish_telemetry(result)
        elif isinstance(result, RspFrame):
            self._note_refusal(result)
        elif isinstance(result, StatusFrame):
            log.debug("the Biscuit reported its status")
        elif isinstance(result, ErrorFrame):
            self._biscuit_says(BISCUIT_ERROR, result.error)
            log.warning("the Biscuit reported an error")
        elif isinstance(result, TimeRequest):
            self._answer_time_request()
        elif isinstance(result, Unknown):
            # Not the line: it can name a network or a device. The capture tool
            # shows lines, with what they name replaced.
            log.debug("a line of %d characters was not read (%s)", len(line), result.reason)

    def _answer_time_request(self) -> None:
        """Reply to TIME:REQUEST: on the loop, at most once per interval.

        Every request used to start a GATT write, so a device that repeated
        the line could queue writes without bound.
        """
        ble, loop = self._ble, self._loop
        if ble is None or loop is None:
            return
        if not self._time_sync_gate.allow(time.monotonic()):
            return
        future = asyncio.run_coroutine_threadsafe(ble.send_time_sync(), loop)
        future.add_done_callback(_log_time_sync_failure)

    def _note(self, obs: Observation) -> None:
        """An observation, to wherever it may go: what may be known of it decides ``sighting``."""
        seen = sighting(obs, self.policy(self.heard))
        if seen is None:
            return
        if not seen.live_only:
            self.counts[seen.kind] += 1
        self.heard.note(seen, looked_for=self.scan.looked_for(seen.detail))
        # Not each beacon: a network sends about ten a second, and every one
        # would be a new state for Home Assistant to keep.
        if seen.id and not (seen.live_only or seen.beacon):
            self.pub.publish_sighting(seen)

    # -- helpers ---------------------------------------------------------

    def policy(self, table: HeardTable) -> Policy:
        """The operator's choices, for sightings that go into ``table``."""
        privacy = self.cfg.privacy
        return Policy(
            mac_mode=privacy.mac_mode,
            mac_hash_key=privacy.mac_hash_key,
            min_rssi=self.min_rssi,
            drop_randomised=privacy.drop_randomised,
            ref_key=table.ref_key,
        )

    def _set_scan_state(self, state: str, kind: str = "") -> None:
        self.scan.written(state, kind)
        self.pub.publish_scan_state(self.scan.key)

    # -- audit log -------------------------------------------------------

    def _here(self) -> dict[str, str]:
        """What a record says about the Biscuit on this transport."""
        return {"node": self.cfg.node.node_id, "device": self.connected}

    def put_on_record(self, entry: dict[str, Any]) -> Future[bool]:
        """Write it in another thread: a slow disk must not hold up the loop, or a Stop."""
        written = self._audit.put(entry)
        asyncio.get_running_loop().run_in_executor(None, self._audit.drain)
        return written

    def note(self, key: str, kind: str, caller: Caller, detail: str = "") -> None:
        """Something that the app did itself, and that is no command to a device."""
        node = self.cfg.node.node_id
        self.put_on_record(audit.record(audit.DONE, key, kind, caller, node=node, detail=detail))

    def _on_record(self, event: str, key: str, caller: Caller, **about: str) -> None:
        about = {**self._here(), **about}
        self.put_on_record(audit.of_command(event, INDEX[key], caller, **about))

    def _note_refused(self, payload: dict, caller: Caller, code: str) -> None:
        spec = catalogue_entry(payload)
        if spec is not None and spec.audited:
            self._on_record(audit.REFUSED, spec.key, caller, detail=code)

    def note_from_interface(
        self, event: str, key: str, caller: Caller, code: str, **about: str
    ) -> None:
        """Put on record what became of a command that did not get past the interface.

        ``about`` names the Biscuit when it is not the one on this transport.
        """
        spec = INDEX.get(key)
        if spec is not None and spec.audited:
            self._on_record(event, key, caller, detail=code, **about)

    def _reply(self, payload: object, ok: bool, error: str = "", extra: dict | None = None) -> None:
        command = payload.get("command") if isinstance(payload, dict) else None
        result = {"ok": ok, "command": command}
        if error:
            result["error"] = error
        if extra:
            result.update(extra)
        try:
            self.pub.publish_command_result(result)
        except Exception:
            log.warning("failed to publish command result", exc_info=True)
