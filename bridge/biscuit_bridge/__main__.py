"""Entry point: wire the UART reader to the MQTT publisher.

    python -m biscuit_bridge --config /config/bridge.toml

Runs until SIGINT/SIGTERM, then marks the node offline cleanly.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys

from . import __version__
from .commands import CommandContext, handle_command
from .config import load
from .identity import MacMode, is_locally_administered, pseudonymise
from .mqtt_publisher import MqttPublisher, slugify
from .parser import BTObservation, ErrorFrame, Telemetry, Unknown, parse_line
from .uart_reader import UartReader

log = logging.getLogger("biscuit_bridge")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="biscuit_bridge")
    ap.add_argument("--config", default="/config/bridge.toml")
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    cfg = load(args.config)
    log.info("starting bridge for node %s", cfg.node.node_id)

    pub = MqttPublisher(cfg)
    reader = UartReader(cfg.serial)

    # mutable runtime state the command handler can adjust
    state = {"min_rssi": cfg.privacy.min_rssi}

    ctx = CommandContext(
        allow_uart_write=False,
        set_min_rssi=lambda v: state.__setitem__("min_rssi", v),
        reannounce=pub._publish_discovery,  # noqa: SLF001 - intentional internal call
    )

    def on_command(payload: dict) -> None:
        result = handle_command(payload, ctx)
        log.info("command %s -> %s", payload.get("command"), result.get("ok"))
        pub.publish_command_result(result)

    pub.set_command_handler(on_command)

    unknown_count = 0

    def on_line(line: str) -> None:
        nonlocal unknown_count
        result = parse_line(line)
        if isinstance(result, BTObservation):
            if result.rssi < state["min_rssi"]:
                return
            if cfg.privacy.drop_randomised and is_locally_administered(result.mac):
                return
            display_id = pseudonymise(
                result.mac, cfg.privacy.mac_mode, cfg.privacy.mac_hash_key
            )
            pub.publish_observation(result, display_id)
        elif isinstance(result, Telemetry):
            pub.publish_telemetry(result)
        elif isinstance(result, ErrorFrame):
            log.warning("firmware error frame: %s", result.error)
        elif isinstance(result, Unknown):
            unknown_count += 1
            if unknown_count % 100 == 1:
                log.debug("unparsed line (%s): %r", result.reason, result.line[:80])

    stopping = {"flag": False}

    def shutdown(signum, frame):
        if stopping["flag"]:
            return
        stopping["flag"] = True
        log.info("shutting down")
        reader.stop()
        pub.disconnect()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    pub.connect()
    try:
        reader.read_lines(on_line)
    except KeyboardInterrupt:
        shutdown(None, None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
