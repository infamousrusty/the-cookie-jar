"""Command handling: Home Assistant -> node, over the confirmed BLE protocol.

The Biscuit's BLE control grammar is publicly documented (see
docs/biscuit-ble-protocol.md), so the scan start/stop commands below are
**confirmed** and enabled — no more guessing or UART-write gating. Every HA
command is validated against an allow-list and translated to a Biscuit
``CMD:<command>:[params]`` string (device commands) or handled by the runner
(connection management / local filters).

Command buckets:
  * device   - translated to a Biscuit CMD string and written over BLE.
  * conn     - connection management handled by the runner (discover/connect/…).
  * local    - serviced by the bridge itself (ping / RSSI floor / re-announce).

Design choices:
  * Only the documented commands are emitted. Firmware has more capability
    (wardrive, GPS/GPX, 802.15.4, offensive modes) but those are NOT part of
    the documented BLE integration surface, so we do not emit guessed frames
    for them. They are tracked as future work in the docs.
  * This module is pure logic (no I/O), so it is fully unit-tested.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# HA command name -> bucket
DEVICE_COMMANDS = {"start_wifi_scan", "start_bt_scan", "stop_scan"}
CONN_COMMANDS = {"discover", "connect", "disconnect"}
LOCAL_COMMANDS = {"ping", "get_status", "set_min_rssi", "reannounce"}


class CommandError(ValueError):
    """Raised for a malformed or disallowed command."""


@dataclass
class CommandPlan:
    bucket: str                 # "device" | "conn" | "local"
    command: str                # the HA command name
    ble_command: Optional[str] = None   # the Biscuit CMD string, for "device"
    args: Optional[dict] = None          # validated args for "conn"/"local"


def plan(payload: dict) -> CommandPlan:
    """Validate an HA command dict and return an execution plan.

    Raises CommandError on anything unknown or malformed, so the caller can
    reply with a clear error and never acts on an unvalidated command.
    """
    if not isinstance(payload, dict):
        raise CommandError("payload_not_object")
    command = str(payload.get("command", "")).strip().lower()
    if not command:
        raise CommandError("missing_command")

    if command in DEVICE_COMMANDS:
        return CommandPlan(bucket="device", command=command,
                           ble_command=_to_ble_command(command, payload))
    if command in CONN_COMMANDS:
        return CommandPlan(bucket="conn", command=command,
                           args=_validate_conn_args(command, payload))
    if command in LOCAL_COMMANDS:
        return CommandPlan(bucket="local", command=command,
                           args=_validate_local_args(command, payload))
    raise CommandError("unknown_command")


def _to_ble_command(command: str, payload: dict) -> str:
    if command == "start_wifi_scan":
        mode = str(payload.get("mode", "ap")).strip().lower()
        if mode == "ap":
            return "CMD:scanap:"
        if mode == "all":
            return "CMD:scanall:"
        raise CommandError("bad_mode")  # only documented modes
    if command == "start_bt_scan":
        # The documented BT scan takes type=all; reject undocumented types.
        bt_type = str(payload.get("type", "all")).strip().lower()
        if bt_type != "all":
            raise CommandError("bad_type")
        return "CMD:sniffbt:type=all"
    if command == "stop_scan":
        return "CMD:stopscan:"
    raise CommandError("unhandled_device_command")


def _validate_conn_args(command: str, payload: dict) -> dict:
    if command == "connect":
        address = str(payload.get("address", "")).strip()
        if not address:
            raise CommandError("missing_address")
        # Accept a BLE MAC or a platform BLE UUID (macOS). Keep it conservative.
        if not _looks_like_ble_address(address):
            raise CommandError("bad_address")
        return {"address": address}
    return {}


def _validate_local_args(command: str, payload: dict) -> dict:
    if command == "set_min_rssi":
        try:
            value = int(payload["value"])
        except (KeyError, ValueError, TypeError):
            raise CommandError("bad_value")
        if not (-120 <= value <= 0):
            raise CommandError("out_of_range")
        return {"value": value}
    return {}


def _looks_like_ble_address(addr: str) -> bool:
    # Colon-separated MAC, or a dash/hex UUID (macOS CoreBluetooth identifier).
    import re
    if re.match(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", addr):
        return True
    if re.match(r"^[0-9A-Fa-f-]{32,40}$", addr):
        return True
    return False
