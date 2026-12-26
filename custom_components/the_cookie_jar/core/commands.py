"""Command handling: Home Assistant -> node, over the confirmed BLE protocol.

The Biscuit's BLE control grammar is publicly documented (see
docs/biscuit-ble-protocol.md), so the scan start/stop commands below are
**confirmed** and enabled. Every HA command is validated against an allow-list
and translated to a Biscuit ``CMD:<command>:[params]`` string (device commands)
or handled by the runner (connection management / local filters).

Command buckets:
  * device   - translated to a Biscuit CMD string and written over BLE.
  * conn     - connection management handled by the runner (discover/connect/…).
  * local    - serviced by the bridge itself (ping / RSSI floor / re-announce).
  * attack   - a gated device command (see the interlocks below).

Argument validation (defence in depth)
---------------------------------------
Operator-supplied ``args`` are never concatenated into the BLE frame raw. They
are parsed into ``name=value`` pairs and each pair is checked against the
command's declared parameter allow-list (``catalogue.CommandSpec.params``):

  * a parameter whose name the command does not declare is rejected;
  * a value that fails its ``ParamKind`` rule is rejected;
  * a command's identity parameters (``fixed_params``) are not operator-
    settable, so no argument can turn one command into another;
  * only validated values are composed into the frame, which is then length-
    checked against the parser's line limit.

This module is pure logic (no I/O), so it is fully unit-tested.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .catalogue import (
    INDEX,
    MAX_COMMAND_LEN,
    MAX_TARGETS,
    WIFI_SCAN_MODES,
    CommandSpec,
    ParamKind,
    build_cmd,
)

# HA command name -> bucket
DEVICE_COMMANDS = {"start_wifi_scan", "start_bt_scan", "stop_scan"}
CONN_COMMANDS = {"discover", "connect", "disconnect", "release"}
LOCAL_COMMANDS = {"ping", "get_status", "set_min_rssi", "reannounce"}
# "run" executes any catalogue entry by key (incl. gated attacks).

_MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
_HEX_RE = re.compile(r"^(?:[0-9A-Fa-f]{2})+$")
_FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Characters that would break the line-delimited BLE frame or its param grammar
# if they appeared inside an operator value.
_FRAME_BREAK = set("\r\n")
_PARAM_DELIMS = set(",;=")
# Scalar values (passwords, single SSIDs, ...) are short; list values (targets,
# ssids) are bounded instead by their element count and per-element rules, so
# the blanket cap here is the frame ceiling and the real bound is per kind.
_MAX_VALUE_LEN = MAX_COMMAND_LEN
_MAX_CREDENTIAL_LEN = 64  # WPA passphrase 8-63, or 64 hex PSK
# Why a command from the app's page is not sent: it was meant for a Biscuit that is
# not the connected one any more.
OTHER_BISCUIT = "other_biscuit"
# What stands in ``CommandPlan.shown`` where the frame has a password.
HIDDEN = "(hidden)"


class CommandError(ValueError):
    """Raised for a malformed or disallowed command."""


@dataclass
class CommandPlan:
    bucket: str  # "device" | "conn" | "local" | "attack"
    command: str  # the HA command name / catalogue key
    # The Biscuit CMD string, for device/attack. It can hold a password, so it goes to
    # the Biscuit and nowhere else: a log, a record or an answer gets ``shown``.
    ble_command: str | None = field(default=None, repr=False)
    shown: str = ""
    args: dict = field(default_factory=dict, repr=False)  # validated args
    audit: bool = False  # must be written to the audit log
    is_attack: bool = False  # offensive capability

    @property
    def scan_type(self) -> str:
        """The kind of device a ``sniffbt`` scan is for; "" for every other command."""
        return str(self.args.get("type", ""))


def command_word(ble_command: str) -> str:
    """The word that ``RSP:<word>:`` names the command by: "scanap" of ``CMD:scanap:``."""
    return ble_command.split(":", 2)[1].lower()


def normalised(payload: dict) -> dict:
    """The command as every check has to read it: name and key without spaces, name in lower case.

    Whoever decides something about a command before ``plan()`` does, decides it
    about this, so that all of them mean the same command.
    """
    return {
        **payload,
        "command": str(payload.get("command", "")).strip().lower(),
        "key": str(payload.get("key", "")).strip(),
    }


def catalogue_entry(payload: dict) -> CommandSpec | None:
    """The catalogue entry a ``run`` command names, or ``None``."""
    payload = normalised(payload)
    return INDEX.get(payload["key"]) if payload["command"] == "run" else None


def plan(
    payload: dict, attacks_enabled: bool = False, *, terms_accepted: bool = False
) -> CommandPlan:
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
    payload = normalised(payload)
    command = payload["command"]
    if not command:
        raise CommandError("missing_command")

    if command == "run":
        return _plan_run(payload, attacks_enabled, terms_accepted=terms_accepted)
    if command in DEVICE_COMMANDS:
        frame = _to_ble_command(command, payload)
        return CommandPlan(bucket="device", command=command, ble_command=frame, shown=frame)
    if command in CONN_COMMANDS:
        return CommandPlan(
            bucket="conn", command=command, args=_validate_conn_args(command, payload)
        )
    if command in LOCAL_COMMANDS:
        return CommandPlan(
            bucket="local", command=command, args=_validate_local_args(command, payload)
        )
    raise CommandError("unknown_command")


def _plan_run(payload: dict, attacks_enabled: bool, *, terms_accepted: bool = False) -> CommandPlan:
    spec = INDEX.get(payload["key"])
    if spec is None:
        raise CommandError("unknown_key")

    if spec.attack:
        # Defence in depth: first-run terms acceptance AND the master switch AND
        # an explicit per-invocation confirm that must echo the exact command
        # key. None of the three alone is enough. Checked before the arguments
        # so a gated command cannot even be parsed unless it is authorised.
        if not terms_accepted:
            raise CommandError("terms_not_accepted")
        if not attacks_enabled:
            raise CommandError("attacks_disabled")
        if str(payload.get("confirm", "")) != spec.key:
            raise CommandError("attack_requires_confirm")

    validated = _validate_args(spec, str(payload.get("args", "")))
    ble_command = build_cmd(spec, validated)
    if len(ble_command) > MAX_COMMAND_LEN:
        raise CommandError("command_too_long")

    return CommandPlan(
        bucket="attack" if spec.attack else "device",
        command=spec.key,
        ble_command=ble_command,
        shown=build_cmd(spec, _without_secrets(spec, validated)),
        args=validated,
        audit=spec.audited,
        is_attack=spec.attack,
    )


def _without_secrets(spec: CommandSpec, args: dict[str, str]) -> dict[str, str]:
    secret = {p.name for p in spec.params if p.kind is ParamKind.CREDENTIAL}
    return {name: HIDDEN if name in secret else value for name, value in args.items()}


def _parse_args(args: str) -> dict[str, str]:
    """Parse ``a=1,b=2`` into an ordered dict, rejecting malformed input.

    Values themselves may contain commas or semicolons (e.g. ``channels=1,6,11``,
    ``targets=A,6;B,11``), so splitting is deliberately simple-minded only for
    the ``name=`` boundaries: every field is ``name=value`` and names are plain
    identifiers. Anything else is rejected rather than guessed at.
    """
    out: dict[str, str] = {}
    # Split on commas that introduce a new "name=" field; keep the structured
    # value intact by re-joining fields that are not a new key.
    tokens = args.split(",")
    current_name: str | None = None
    buffer: list[str] = []

    def _flush() -> None:
        if current_name is not None:
            out[current_name] = ",".join(buffer)

    for token in tokens:
        if "=" in token and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
            _flush()
            name, _, value = token.partition("=")
            current_name = name.strip()
            if current_name in out:
                raise CommandError("duplicate_param")
            buffer = [value]
        else:
            if current_name is None:
                raise CommandError("malformed_args")
            buffer.append(token)
    _flush()
    return out


def _validate_args(spec: CommandSpec, args: str) -> dict[str, str]:
    """Validate operator ``args`` against the command's declared allow-list.

    Returns the validated ``name -> value`` map (only declared, checked
    parameters). Raises CommandError on an unknown parameter, a bad value, or a
    missing required one.
    """
    args = args.strip()
    declared = {p.name: p for p in spec.params}
    supplied = _parse_args(args) if args else {}

    for name, value in supplied.items():
        pspec = declared.get(name)
        if pspec is None:
            raise CommandError("unknown_param")
        _validate_value(pspec.kind, value, pspec.allowed)

    for pspec in spec.params:
        if pspec.required and pspec.name not in supplied:
            raise CommandError("args_required")

    if spec.one_of and not any(name in supplied for name in spec.one_of):
        raise CommandError("args_required")

    return supplied


def _reject_unsafe(value: str) -> None:
    if not value:
        raise CommandError("empty_value")
    if len(value) > _MAX_VALUE_LEN:
        raise CommandError("value_too_long")
    if any(ch in _FRAME_BREAK or ord(ch) < 0x20 or "\ud800" <= ch <= "\udfff" for ch in value):
        raise CommandError("bad_value")  # the last are halves of characters: no text


def _validate_value(kind: ParamKind, value: str, allowed: frozenset[str] | None) -> None:
    _reject_unsafe(value)

    if kind is ParamKind.ENUM:
        if not allowed or value not in allowed:
            raise CommandError("bad_value")
        return
    if kind is ParamKind.BOOL:
        if value not in {"true", "false"}:
            raise CommandError("bad_value")
        return
    if kind is ParamKind.MAC:
        if not _MAC_RE.match(value):
            raise CommandError("bad_value")
        return
    if kind is ParamKind.CHANNEL:
        _validate_channel(value)
        return
    if kind is ParamKind.INDEX:
        if not _is_number(value) or not (0 <= int(value) <= 255):
            raise CommandError("bad_value")
        return
    if kind is ParamKind.CHANNELS:
        parts = value.split(",")
        if not (1 <= len(parts) <= 14):
            raise CommandError("bad_value")
        for part in parts:
            _validate_channel(part)
        return
    if kind is ParamKind.HEX:
        if not _HEX_RE.match(value) or len(value) > 64:
            raise CommandError("bad_value")
        return
    if kind is ParamKind.FILE:
        if ".." in value or not _FILE_RE.match(value):
            raise CommandError("bad_value")
        return
    if kind is ParamKind.SSID:
        _validate_ssid(value)
        return
    if kind is ParamKind.CREDENTIAL:
        # A password may be anything printable except the frame/param delimiters.
        if len(value) > _MAX_CREDENTIAL_LEN or any(ch in _PARAM_DELIMS for ch in value):
            raise CommandError("bad_value")
        return
    if kind is ParamKind.SSIDS:
        names = value.split(";")
        if not (1 <= len(names) <= 16):
            raise CommandError("bad_value")
        for name in names:
            _validate_ssid(name)
        return
    if kind is ParamKind.TARGETS:
        _validate_targets(value)
        return
    raise CommandError("bad_value")  # unknown kind — fail closed


def _is_number(value: str) -> bool:
    """Digits as the Biscuit reads them. Python takes many others for some too."""
    return value.isascii() and value.isdigit()


def _validate_channel(value: str) -> None:
    if not _is_number(value) or not (1 <= int(value) <= 196):
        raise CommandError("bad_value")


def _validate_ssid(value: str) -> None:
    # 1..32 bytes (the 802.11 limit), printable, no delimiter that would break
    # the frame or the param grammar.
    if not value or len(value.encode("utf-8")) > 32:
        raise CommandError("bad_value")
    if any(ch in _PARAM_DELIMS or ch in _FRAME_BREAK or ord(ch) < 0x20 for ch in value):
        raise CommandError("bad_value")


def _validate_targets(value: str) -> None:
    """Validate the documented deauth/probe target grammar: ``rec;rec;…`` where
    each record is comma-separated fields (BSSID/STA MAC, channel, SSID)."""
    records = value.split(";")
    if not (1 <= len(records) <= MAX_TARGETS):
        raise CommandError("bad_value")
    for record in records:
        fields = record.split(",")
        if not (1 <= len(fields) <= 4):
            raise CommandError("bad_value")
        for fld in fields:
            if not fld:
                raise CommandError("bad_value")
            # Each field is a MAC, a channel number, or an SSID-like token with
            # no delimiter that could break the frame.
            if _MAC_RE.match(fld) or fld.isdigit():
                continue
            _validate_ssid(fld)


def _to_ble_command(command: str, payload: dict) -> str:
    if command == "start_wifi_scan":
        mode = str(payload.get("mode", "ap")).strip().lower()
        token = WIFI_SCAN_MODES.get(mode)
        if token is None:
            raise CommandError("bad_mode")  # only documented modes
        return f"CMD:{token}:"
    if command == "start_bt_scan":
        # Documented Bluetooth scan targets: validate against the single source
        # of truth (the parameterised ``sniffbt`` catalogue entry) so this path
        # and the catalogue never drift.
        bt_type = str(payload.get("type", "all")).strip().lower()
        allowed = INDEX["sniffbt"].params[0].allowed
        if not allowed or bt_type not in allowed:
            raise CommandError("bad_type")
        return f"CMD:sniffbt:type={bt_type}"
    if command == "stop_scan":
        return "CMD:stopscan:"
    raise CommandError("unhandled_device_command")


def _validate_conn_args(command: str, payload: dict) -> dict:
    if command == "connect":
        address = str(payload.get("address", "")).strip()
        if not address:
            raise CommandError("missing_address")
        # Accept a BLE MAC or a platform BLE UUID (macOS). Keep it conservative.
        if not looks_like_ble_address(address):
            raise CommandError("bad_address")
        return {"address": address}
    return {}


def _validate_local_args(command: str, payload: dict) -> dict:
    if command == "set_min_rssi":
        try:
            value = int(payload["value"])
        except (KeyError, ValueError, TypeError):
            raise CommandError("bad_value") from None
        if not (-120 <= value <= 0):
            raise CommandError("out_of_range")
        return {"value": value}
    return {}


def looks_like_ble_address(addr: str) -> bool:
    # Colon-separated MAC, or a dash/hex UUID (macOS CoreBluetooth identifier).
    if _MAC_RE.match(addr):
        return True
    return bool(re.match(r"^[0-9A-Fa-f-]{32,40}$", addr))
