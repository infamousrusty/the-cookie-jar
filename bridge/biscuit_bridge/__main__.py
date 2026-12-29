"""Entry point: run the BLE<->MQTT bridge (and optional web UI).

    python -m biscuit_bridge --config /config/bridge.toml

Transport "ble" (default) uses the Biscuit's documented GATT control surface for
both observation and control. Transport "uart" runs the optional passive
inter-MCU tap for observation only. Runs until SIGINT/SIGTERM.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
import threading
from functools import partial
from pathlib import Path

from . import __version__, supervisor
from .config import load
from .mqtt_publisher import MqttPublisher
from .preflight import cut_off
from .runner import Runner

log = logging.getLogger("biscuit_bridge")

# sysexits.h EX_CONFIG: the configuration is wrong and a restart cannot help.
EXIT_CONFIG = 78


async def _amain(cfg) -> int:
    # The ways to the Supervisor, where there is one. Three parts of the app use them:
    # the broker it announces, the connection to Home Assistant, the sidebar entry.
    access = supervisor.Access.from_environment()
    pub = MqttPublisher(cfg, service=lambda: supervisor.mqtt_service(access))

    # Client for the upload receiver's admin socket, when the receiver is on.
    # Two users: the admin UI (node management) and the MQTT entities. Neither
    # is needed for BLE control, so a failure here is reported and survived.
    receiver_admin = None
    if cfg.receiver.admin_socket:
        try:
            from .receiver_admin import ReceiverAdmin

            receiver_admin = ReceiverAdmin(cfg.receiver.admin_socket)
        except Exception as exc:
            log.warning("upload receiver client failed to start: %s", exc)

    # What there is to say about this system before anything has been tried.
    host = cut_off(cfg, access.ways)
    if cfg.homeassistant.integration_status:
        from .ha_setup import host_findings

        host += host_findings(cfg.homeassistant.integration_status)
    for finding in host:
        log.warning("set-up needed %s", finding.line())

    runner = Runner(cfg, pub, receiver_status=receiver_admin, host_findings=host)

    # Biscuits that Home Assistant reaches through its Bluetooth proxies, for
    # the Devices view (ADR-0016). Only under a Supervisor, which passes the
    # connection on, and only when the configuration asks for it.
    ha_devices = None
    ha_setup = None
    reminding = None
    if cfg.homeassistant.devices:
        from .ha_devices import HaDevices
        from .ha_setup import HaSetup

        if not access.ways:
            log.warning("homeassistant.devices is on, but there is no way to a Supervisor")
        else:
            ha_devices = HaDevices(access)
            # The integration was put in place before the bridge started; Home
            # Assistant loads it at its next restart, and says so if one is due.
            ha_setup = HaSetup(
                ha_devices,
                cfg.homeassistant.integration_status,
                changed_marker=cfg.homeassistant.changed_marker,
            )
            reminding = asyncio.create_task(ha_setup.remind())
            runner.look_after("telling Home Assistant this app's version", ha_setup.introduce)

    # Recording a Biscuit's raw lines (ADR-0027). Only where the operator has
    # turned it on: without it the interface has nothing to call.
    capture = None
    if cfg.capture.enabled:
        from .capture import CaptureService

        capture = CaptureService()

    # The boards other than a Biscuit (ADR-0070). Those that Home Assistant reaches
    # are reached as the Biscuits there are; one on a port of this machine needs nothing.
    boards = None
    if cfg.boards.registry:
        from .boards import BoardService
        from .ha_boards import HaBoards
        from .platform.registry import Registry
        from .routes import line_transport

        relay = HaBoards(access) if ha_devices is not None else None
        gateways = None
        if cfg.boards.gateways:
            from .gateways import Gateways

            gateways = Gateways(Path(cfg.boards.gateways))
            runner.look_after("letting gateways in", gateways.run)
        boards = BoardService(
            Registry.load(Path(cfg.boards.registry)),
            runner.policy,
            partial(line_transport, home_assistant=relay, gateways=gateways),
            allowed_ports=cfg.boards.ports,
            ha=ha_devices,
            radios=relay,
            gateways=gateways,
            # A container's host name is its app's name, with other dashes.
            app=os.environ.get("HOSTNAME", "").replace("-", "_"),
            put_on_record=runner.put_on_record,
        )
        runner.look_after("looking after the boards", boards.run)
    # The software radio beside the bridge (ADR-0060). The stick that it uses is an option of
    # the add-on, which is put right before anything else is asked about it.
    radio = sticks = None
    if cfg.radio.offered and access.ways:
        from .radio_sticks import Sticks
        from .webui_app.radio import Radio

        sticks = Sticks(access, cfg.radio.stick, Path(cfg.radio.remembered))
        radio = Radio(cfg.radio.socket, cfg.radio.pages, sticks, machines=cfg.radio.machines)
        if cfg.radio.socket and await asyncio.to_thread(sticks.begin):
            threading.Thread(target=sticks.restart, daemon=True).start()

    # What the app's own devices hear goes to the receiver, for those that somebody has
    # switched on (ADR-0093).
    recorder = None
    if receiver_admin is not None and cfg.receiver.keeping:
        from .recorder import Recorder, origins

        listed = origins(runner, ha_devices, boards, cfg.radio.socket)
        recorder = Recorder(Path(cfg.receiver.keeping), receiver_admin, listed)
        runner.look_after("keeping what the app's own devices hear", recorder.run)

    from .debug_log import DebugLog

    def facts():
        yield f"transport {cfg.transport}, radio {'on' if cfg.radio.socket else 'off'}"
        yield f"other machines may {'' if cfg.boards.gateways else 'not '}join"
        if boards is not None:
            yield from boards.facts()

    debug = DebugLog(facts)

    # Optional web UI (add-on device management view).
    aiorunner = None
    if cfg.webui.enabled:
        try:
            from . import webui

            aiorunner = await webui.start(
                runner,
                cfg.webui.host,
                cfg.webui.port,
                cfg.webui.allowed_peers,
                receiver_admin=receiver_admin,
                ha_devices=ha_devices,
                map_settings=cfg.webui.map,
                capture=capture,
                ha_setup=ha_setup,
                names_groups=supervisor.GroupsFromSupervisor(
                    partial(supervisor.installed_version, access)
                ),
                access=access,
                boards=boards,
                radio=radio,
                debug=debug,
                recorder=recorder,
            )
        except Exception as exc:  # web UI is best-effort, not critical
            log.warning("web UI failed to start: %s", exc)

    # Optional UART passive tap feeding the same line handler.
    uart_thread = None
    if cfg.transport == "uart":
        from .uart_reader import UartReader

        reader = UartReader(cfg.serial)

        def _pump():
            reader.read_lines(runner._on_line)

        uart_thread = threading.Thread(target=_pump, daemon=True)
        uart_thread.start()

    # An entry in Home Assistant's sidebar, the first time the app runs. In a
    # thread of its own: nothing waits for it, not even a shutdown.
    if cfg.homeassistant.sidebar_marker:
        threading.Thread(
            target=supervisor.offer_sidebar_entry,
            args=(access, Path(cfg.homeassistant.sidebar_marker)),
            daemon=True,
        ).start()

    watching = None if sticks is None else asyncio.create_task(_watch(sticks))
    loop = asyncio.get_running_loop()

    def _shutdown():
        log.info("shutting down")
        runner.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _shutdown)
        except NotImplementedError:  # pragma: no cover - non-unix
            pass

    try:
        return await runner.run()
    finally:
        if watching is not None:
            watching.cancel()
        if sticks is not None:
            await asyncio.to_thread(sticks.end)
        if reminding is not None:
            reminding.cancel()
        if aiorunner is not None:
            await aiorunner.cleanup()
        if capture is not None:
            await capture.aclose()
        if ha_devices is not None:
            await ha_devices.close()


async def _watch(sticks) -> None:
    """Let go of the radio's stick when it stays away (radio_sticks.py)."""
    while True:
        await asyncio.sleep(10)
        await asyncio.to_thread(sticks.look)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="biscuit_bridge")
    ap.add_argument("--config", default="/config/bridge.toml")
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)

    level = getattr(logging, args.log_level.upper(), logging.INFO)
    # Set at the output as well, or what the debug log asks for would come out here too.
    output = logging.StreamHandler()
    output.setLevel(level)
    logging.basicConfig(
        level=level,
        handlers=[output],
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # At DEBUG it writes every command out, and there can be a password in one.
    logging.getLogger("bleak").setLevel(max(logging.INFO, logging.getLogger().level))

    # A configuration the bridge cannot run with is the operator's to fix: say
    # what is wrong on one line and stop. A traceback buries the one useful
    # fact. Broker settings are not among these: one that cannot be used stops
    # the broker connection only, and is reported as a set-up finding.
    try:
        cfg = load(args.config)
    except ValueError as exc:  # every refusal in config.load() and validate()
        log.error("configuration error: %s", exc)
        return EXIT_CONFIG
    log.info("starting bridge for node %s (transport=%s)", cfg.node.node_id, cfg.transport)
    try:
        return asyncio.run(_amain(cfg))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
