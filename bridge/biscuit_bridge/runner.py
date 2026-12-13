"""Async orchestrator: BLE transport <-> MQTT <-> commands <-> web UI.

Holds the live state of one bridge instance (discovered Biscuit devices, the
currently connected device, scan state, observation counts) and drives it from
two command sources that feed one queue:

  * Home Assistant, via the MQTT ``cmd`` topic.
  * The add-on web UI (device list / select / manage), via submit_command().

Both go through the same validated command planner (commands.plan), so the UI
and HA cannot do anything the other can't, and nothing unvalidated is executed.

Because a Biscuit allows only ONE BLE central at a time, this runner owns at
most one connection and switches it on a ``connect`` command.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from .ble_transport import BiscuitBleClient, DiscoveredDevice, discover
from .commands import CommandError, plan
from .config import BridgeConfig
from .identity import MacMode, is_locally_administered, pseudonymise
from .mqtt_publisher import MqttPublisher
from .parser import (
    APObservation,
    BTObservation,
    ErrorFrame,
    RspFrame,
    STAObservation,
    StatusFrame,
    Telemetry,
    TimeRequest,
    Unknown,
    parse_line,
)

log = logging.getLogger("biscuit_bridge.runner")


class Runner:
    def __init__(self, cfg: BridgeConfig, pub: MqttPublisher):
        self.cfg = cfg
        self.pub = pub
        self._queue: asyncio.Queue = asyncio.Queue()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ble: Optional[BiscuitBleClient] = None
        self._stop = asyncio.Event()

        # live state (surfaced to the web UI and MQTT)
        self.devices: list[DiscoveredDevice] = []
        self.connected: str = ""
        self.scan_state: str = "idle"
        self.min_rssi: int = cfg.privacy.min_rssi
        self.counts = {"bt": 0, "ap": 0, "sta": 0}
        self.last_error: str = ""

    # -- command intake --------------------------------------------------

    def enqueue_threadsafe(self, payload: dict) -> None:
        """Called from the paho MQTT thread; hand the command to the loop."""
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, payload)

    async def submit_command(self, payload: dict) -> None:
        """Called from the web UI (same loop)."""
        await self._queue.put(payload)

    def state_snapshot(self) -> dict:
        return {
            "node_id": self.cfg.node.node_id,
            "name": self.cfg.node.name,
            "transport": self.cfg.transport,
            "devices": [d.as_dict() for d in self.devices],
            "connected": self.connected,
            "scan_state": self.scan_state,
            "min_rssi": self.min_rssi,
            "counts": dict(self.counts),
            "last_error": self.last_error,
        }

    # -- lifecycle -------------------------------------------------------

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.pub.set_command_handler(self.enqueue_threadsafe)
        self.pub.connect()

        tasks = [asyncio.create_task(self._command_loop())]
        if self.cfg.transport == "ble":
            tasks.append(asyncio.create_task(self._discovery_loop()))
            if self.cfg.ble.auto_connect:
                await self._queue.put(
                    {"command": "connect", "address": self.cfg.ble.auto_connect}
                )
        await self._stop.wait()
        for t in tasks:
            t.cancel()
        await self._teardown()

    def stop(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)

    async def _teardown(self) -> None:
        if self._ble is not None:
            await self._ble.disconnect()
        self.pub.disconnect()

    # -- loops -----------------------------------------------------------

    async def _discovery_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.devices = await discover(self.cfg.ble.discover_timeout)
                self.pub.publish_devices([d.as_dict() for d in self.devices])
            except Exception as exc:  # BLE adapter hiccups shouldn't kill us
                self.last_error = f"discover: {exc}"
                log.warning("discovery failed: %s", exc)
            await asyncio.sleep(self.cfg.ble.discover_interval)

    async def _command_loop(self) -> None:
        while not self._stop.is_set():
            payload = await self._queue.get()
            try:
                await self._execute(payload)
            except CommandError as exc:
                self._reply(payload, ok=False, error=str(exc))
            except Exception as exc:
                self.last_error = str(exc)
                self._reply(payload, ok=False, error=f"exception:{exc}")
                log.exception("command failed")

    # -- execution -------------------------------------------------------

    async def _execute(self, payload: dict) -> None:
        p = plan(payload)
        if p.bucket == "local":
            return self._execute_local(p, payload)
        if p.bucket == "conn":
            return await self._execute_conn(p)
        if p.bucket == "device":
            return await self._execute_device(p)

    def _execute_local(self, p, payload) -> None:
        if p.command == "set_min_rssi":
            self.min_rssi = p.args["value"]
            self._reply(payload, ok=True, extra={"value": self.min_rssi})
        elif p.command == "reannounce":
            self.pub._publish_discovery()  # noqa: SLF001
            self._reply(payload, ok=True)
        else:  # ping / get_status
            self._reply(payload, ok=True, extra={"state": self.state_snapshot()})

    async def _execute_conn(self, p) -> None:
        if p.command == "discover":
            self.devices = await discover(self.cfg.ble.discover_timeout)
            self.pub.publish_devices([d.as_dict() for d in self.devices])
            self._reply({"command": "discover"}, ok=True,
                        extra={"count": len(self.devices)})
        elif p.command == "connect":
            await self._connect(p.args["address"])
        elif p.command == "disconnect":
            await self._disconnect()

    async def _execute_device(self, p) -> None:
        if self._ble is None or not self._ble.is_connected:
            raise CommandError("not_connected")
        await self._ble.send(p.ble_command)
        if p.command == "stop_scan":
            self._set_scan_state("idle")
        elif p.command == "start_wifi_scan":
            self._set_scan_state("wifi")
        elif p.command == "start_bt_scan":
            self._set_scan_state("bt")
        self._reply({"command": p.command}, ok=True, extra={"sent": p.ble_command})

    async def _connect(self, address: str) -> None:
        if self.cfg.transport != "ble":
            raise CommandError("ble_transport_disabled")
        await self._disconnect()
        self._ble = BiscuitBleClient(address, on_line=self._on_line)
        await self._ble.connect()
        self.connected = address
        self.pub.publish_connected(address)
        self._reply({"command": "connect"}, ok=True, extra={"address": address})

    async def _disconnect(self) -> None:
        if self._ble is not None:
            await self._ble.disconnect()
            self._ble = None
        self.connected = ""
        self._set_scan_state("idle")
        self.pub.publish_connected("")

    # -- line handling (from BLE notify or UART) -------------------------

    def _on_line(self, line: str) -> None:
        result = parse_line(line)
        if isinstance(result, BTObservation):
            self._handle_bt(result)
        elif isinstance(result, APObservation):
            self.counts["ap"] += 1
            self.pub.publish_ap(result)
        elif isinstance(result, STAObservation):
            if result.rssi is not None and result.rssi < self.min_rssi:
                return
            self.counts["sta"] += 1
            self.pub.publish_sta(result)
        elif isinstance(result, Telemetry):
            self.pub.publish_telemetry(result)
        elif isinstance(result, RspFrame):
            log.debug("RSP %s=%s", result.command, result.result)
        elif isinstance(result, StatusFrame):
            log.debug("STATUS %s %s", result.code, result.text)
        elif isinstance(result, ErrorFrame):
            self.last_error = result.error
            log.warning("device error: %s", result.error)
        elif isinstance(result, TimeRequest):
            # Answer the time request on the next loop iteration.
            if self._ble is not None and self._loop is not None:
                asyncio.run_coroutine_threadsafe(
                    self._ble.send_time_sync(), self._loop
                )
        elif isinstance(result, Unknown):
            log.debug("unparsed (%s): %r", result.reason, result.line[:80])

    def _handle_bt(self, obs: BTObservation) -> None:
        if obs.rssi < self.min_rssi:
            return
        if self.cfg.privacy.drop_randomised and is_locally_administered(obs.mac):
            return
        display_id = pseudonymise(
            obs.mac, self.cfg.privacy.mac_mode, self.cfg.privacy.mac_hash_key
        )
        self.counts["bt"] += 1
        self.pub.publish_observation(obs, display_id)

    # -- helpers ---------------------------------------------------------

    def _set_scan_state(self, state: str) -> None:
        self.scan_state = state
        self.pub.publish_scan_state(state)

    def _reply(self, payload: dict, ok: bool, error: str = "",
               extra: Optional[dict] = None) -> None:
        result = {"ok": ok, "command": payload.get("command")}
        if error:
            result["error"] = error
        if extra:
            result.update(extra)
        try:
            self.pub.publish_command_result(result)
        except Exception:
            pass
