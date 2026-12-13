"""Command handling: Home Assistant -> node.

Commands arrive from HA on ``biscuit/<node_id>/cmd`` as JSON. The bridge
validates them against an allow-list and, for commands that must reach the
Biscuit firmware, would translate them to the UART command protocol.

IMPORTANT — current status:
  The exact UART command framing is NOT confirmed on hardware (the firmware
  analysis recovered the record format but not the full command grammar). So by
  default the bridge runs in ``observe`` mode: it ACCEPTS only commands it can
  service itself (query status, set the local RSSI filter, re-announce
  discovery) and REFUSES anything that would write to the UART, returning a
  clear error. Write-to-UART is gated behind an explicit ``allow_uart_write``
  flag an operator must set once the framing is verified, so we never blindly
  inject guessed frames onto the inter-MCU bus.

This keeps "remote control from HA" real and useful today (the node is
controllable for everything the bridge owns) without pretending to drive
firmware paths we have not validated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

# Commands the bridge can fully service on its own, with no UART write.
LOCAL_COMMANDS = {"ping", "get_status", "set_min_rssi", "reannounce"}

# Commands that would require writing to the UART (need verified framing).
UART_COMMANDS = {"scan_start", "scan_stop", "set_channel", "set_role"}


@dataclass
class CommandContext:
    allow_uart_write: bool
    set_min_rssi: Callable[[int], None]
    reannounce: Callable[[], None]
    uart_write: Optional[Callable[[str], None]] = None


def handle_command(payload: dict, ctx: CommandContext) -> dict:
    """Validate and execute a command; return a result dict for cmd/result."""
    cmd = str(payload.get("command", "")).strip().lower()
    if not cmd:
        return {"ok": False, "error": "missing_command"}

    if cmd in LOCAL_COMMANDS:
        return _handle_local(cmd, payload, ctx)

    if cmd in UART_COMMANDS:
        if not ctx.allow_uart_write:
            return {
                "ok": False,
                "command": cmd,
                "error": "uart_write_disabled",
                "detail": (
                    "UART command framing is unverified; set allow_uart_write "
                    "only after confirming the protocol on hardware"
                ),
            }
        if ctx.uart_write is None:
            return {"ok": False, "command": cmd, "error": "no_uart_writer"}
        # Translation of validated commands to frames goes here once the
        # grammar is confirmed. Deliberately not guessed.
        return {"ok": False, "command": cmd, "error": "framing_not_implemented"}

    return {"ok": False, "command": cmd, "error": "unknown_command"}


def _handle_local(cmd: str, payload: dict, ctx: CommandContext) -> dict:
    if cmd in ("ping", "get_status"):
        return {"ok": True, "command": cmd}
    if cmd == "set_min_rssi":
        try:
            value = int(payload["value"])
        except (KeyError, ValueError, TypeError):
            return {"ok": False, "command": cmd, "error": "bad_value"}
        if not (-120 <= value <= 0):
            return {"ok": False, "command": cmd, "error": "out_of_range"}
        ctx.set_min_rssi(value)
        return {"ok": True, "command": cmd, "value": value}
    if cmd == "reannounce":
        ctx.reannounce()
        return {"ok": True, "command": cmd}
    return {"ok": False, "command": cmd, "error": "unhandled"}
