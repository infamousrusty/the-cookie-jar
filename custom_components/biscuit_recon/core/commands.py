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

from .catalogue import INDEX, build_cmd

# HA command name -> bucket
DEVICE_COMMANDS = {"start_wifi_scan", "start_bt_scan", "stop_scan"}
CONN_COMMANDS = {"discover", "connect", "disconnect"}
LOCAL_COMMANDS = {"ping", "get_status", "set_min_rssi", "reannounce"}
# "run" executes any catalogue entry by key (incl. gated attacks).


class CommandError(ValueError):
    """Raised for a malformed or disallowed command."""


@dataclass
class CommandPlan:
    bucket: str                 # "device" | "conn" | "local" | "attack"
    command: str                # the HA command name / catalogue key
    ble_command: Optional[str] = None   # the Biscuit CMD string, for device/attack
    args: Optional[dict] = None          # validated args
    audit: bool = False                  # must be written to the audit log
    is_attack: bool = False              # offensive capability


def plan(payload: dict, attacks_enabled: bool = False, *,
         terms_accepted: bool = False) -> CommandPlan:
    """Validate an HA command dict and return an execution plan.

    Raises CommandError on anything unknown or malformed, so the caller can
    reply with a clear error and never acts on an unvalidated command.

    Offensive commands are gated by **three independent interlocks**, all
    required (defence in depth):

      * ``terms_accepted`` — the first-run legal acknowledgement has been
        recorded for this device (see ``legal.py``). The caller resolves this
        from its immutable acceptance ledger before calling.
      * ``attacks_enabled`` — the deployment master switch.
      * an explicit per-invocation ``confirm`` that echoes the command key.

    None of the three alone is sufficient. The checks are evaluated in that
    order so the most fundamental (legal authority) is reported first.
    """
    if not isinstance(payload, dict):
        raise CommandError("payload_not_object")
    command = str(payload.get("command", "")).strip().lower()
    if not command:
        raise CommandError("missing_command")

    if command == "run":
        return _plan_run(payload, attacks_enabled, terms_accepted=terms_accepted)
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


def _plan_run(payload: dict, attacks_enabled: bool, *,
              terms_accepted: bool = False) -> CommandPlan:
    key = str(payload.get("key", "")).strip()
    spec = INDEX.get(key)
    if spec is None:
        raise CommandError("unknown_key")

    args = str(payload.get("args", "")).strip()
    if spec.requires_args and not args:
        raise CommandError("args_required")

    if spec.attack:
        # Defence in depth: first-run terms acceptance AND the master switch AND
        # an explicit per-invocation confirm that must echo the exact command
        # key. None of the three alone is enough.
        if not terms_accepted:
            raise CommandError("terms_not_accepted")
        if not attacks_enabled:
            raise CommandError("attacks_disabled")
        if str(payload.get("confirm", "")) != spec.key:
            raise CommandError("attack_requires_confirm")

    return CommandPlan(
        bucket="attack" if spec.attack else "device",
        command=spec.key,
        ble_command=build_cmd(spec, args),
        args={"args": args},
        audit=spec.audited,
        is_attack=spec.attack,
    )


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
